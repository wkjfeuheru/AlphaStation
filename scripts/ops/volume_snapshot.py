"""Container-side copy of quiescent Compose volumes. Incremental objects are content addressed."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import tarfile

BASE_VOLUMES = ("pg-data", "object-data", "workspace-data")
VOLUMES = (*BASE_VOLUMES, "redis-data")
QDRANT_VOLUME = "qdrant-memory"
ALL_VOLUMES = (*VOLUMES, QDRANT_VOLUME)
BOUND_ARCHIVE = "bound-files.json"


def supported_volumes(volumes):
    return tuple(volumes) in (BASE_VOLUMES, VOLUMES, ALL_VOLUMES)


def manifest_volumes(manifest):
    volumes = tuple(manifest.get("volumes", BASE_VOLUMES))
    if not supported_volumes(volumes):
        raise ValueError("Unsupported backup volume manifest")
    return volumes


def archive_name(volume):
    return "object-data.json" if volume == "object-data" else volume + ".tar.gz"


def attachment_key(name):
    path = PurePosixPath(name)
    if ".." in path.parts:
        raise ValueError("Attachment contains a parent path")
    if path != PurePosixPath("/workspaces") and path.is_relative_to("/workspaces"):
        return None
    if path != PurePosixPath("/mnt/bind") and path.is_relative_to("/mnt/bind"):
        return path.relative_to("/mnt/bind").as_posix()
    raise ValueError("Attachment uses a path outside the managed and bound backup roots")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _store_blob(path, blobs, key, mismatch_message):
    blob = blobs / key
    if not blob.exists():
        pending = blobs / (key + "." + str(os.getpid()) + ".tmp")
        shutil.copyfile(path, pending)
        os.replace(pending, blob)
    if digest(blob) != key:
        raise ValueError(mismatch_message)


def copy_objects(volume, archive, blob_dir):
    records = []
    blob_dir.mkdir(exist_ok=True)
    for path in sorted(volume.rglob("*")):
        info = path.lstat()
        row = {
            "path": path.relative_to(volume).as_posix(),
            "mode": stat.S_IMODE(info.st_mode),
            "uid": info.st_uid,
            "gid": info.st_gid,
            "dir": path.is_dir(),
        }
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("Unsupported MinIO storage entry")
        if path.is_file():
            key = digest(path)
            _store_blob(path, blob_dir, key, "MinIO backup checksum mismatch")
            row["sha256"] = key
        records.append(row)
    archive.write_text(json.dumps(records), encoding="utf8")


def validate_objects(volume, records, blobs):
    root = volume.resolve()
    seen = set()
    for row in records:
        name = PurePosixPath(row["path"])
        path = volume / name
        if (name.is_absolute() or not name.parts or ".." in name.parts or name in seen
                or not path.resolve().is_relative_to(root)):
            raise ValueError("Invalid archived path")
        seen.add(name)
        if not row["dir"]:
            key = row["sha256"]
            if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
                raise ValueError("Invalid archive digest")
            blob = blobs / key
            if digest(blob) != key:
                raise ValueError("MinIO backup checksum mismatch")


def restore_objects(volume, records, blobs):
    for row in records:
        path = volume / row["path"]
        if row["dir"]:
            path.mkdir(parents=True, exist_ok=True)
        else:
            shutil.copyfile(blobs / row["sha256"], path)
        os.chown(path, row["uid"], row["gid"])
        os.chmod(path, row["mode"])


def checked_bound_path(root, relative):
    path = root / relative
    name = PurePosixPath(relative)
    if name.is_absolute() or not name.parts or ".." in name.parts or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Invalid bound attachment path")
    if any(part.is_symlink() for part in (path, *path.parents) if part != root and root in part.parents):
        raise ValueError("Bound attachment path contains a symbolic link")
    return path


def copy_bound(root, archive, blobs, attachments):
    blobs.mkdir(exist_ok=True)
    records = {}
    count = 0
    for relative, expected, *receipt in attachments:
        path = checked_bound_path(root, relative)
        if receipt == [True]:
            if path.exists():
                raise ValueError("A cleared bound attachment still exists")
            continue
        count += 1
        if not path.is_file():
            raise ValueError("A bound attachment is missing")
        key = digest(path)
        if expected != key:
            raise ValueError("Bound attachment checksum mismatch")
        _store_blob(path, blobs, key, "Bound attachment backup checksum mismatch")
        for item in [path, *(p for p in path.parents if root in p.parents)]:
            info = item.stat()
            name = item.relative_to(root).as_posix()
            records[name] = {
                "path": name, "mode": stat.S_IMODE(info.st_mode), "uid": info.st_uid,
                "gid": info.st_gid, "dir": item.is_dir(),
                **({"sha256": key} if item == path else {}),
            }
    archive.write_text(json.dumps([records[key] for key in sorted(records)], ensure_ascii=False), encoding="utf8")
    return count


def restore_bound(root, archive, blobs):
    if not root.is_dir() or any(root.iterdir()):
        raise ValueError("Bound attachments need a new empty destination directory")
    records = json.loads(archive.read_text(encoding="utf8"))
    validate_objects(root, records, blobs)
    restore_objects(root, records, blobs)


def main(action):
    store = Path("/backup")
    snap = store / os.environ["SNAPSHOT"]
    manifest = snap / "manifest.json"
    if action == "backup":
        volumes = tuple(os.getenv("SNAPSHOT_VOLUMES", ",".join(VOLUMES)).split(","))
        if not supported_volumes(volumes):
            raise ValueError("Unsupported backup volumes")
        snap.mkdir()
        hashes = {}
        for name in volumes:
            source = Path("/volumes") / name
            archive = snap / archive_name(name)
            if name == "object-data":
                copy_objects(source, archive, store / "blobs")
            else:
                with tarfile.open(archive, "w:gz", compresslevel=2) as tar:
                    tar.add(source, arcname=".")
            hashes[archive.name] = digest(archive)
        attachments = json.load(sys.stdin)
        count = 0
        if attachments:
            mountinfo = Path("/proc/self/mountinfo").read_text().splitlines()
            if not any(line.split()[4] == "/mnt/bind" for line in mountinfo):
                raise ValueError("Missing bound attachment mount")
            archive = snap / BOUND_ARCHIVE
            count = copy_bound(Path("/mnt/bind"), archive, store / "blobs", attachments)
            if count:
                hashes[archive.name] = digest(archive)
            else:
                archive.unlink()
        manifest.write_text(json.dumps({"source": os.environ["PROJECT"], "files": hashes,
                                        "volumes": volumes, "bound_attachments": count}), encoding="utf8")
        return {"volumes": volumes, "bound_attachments": count}
    data = json.loads(manifest.read_text(encoding="utf8"))
    volumes = manifest_volumes(data)
    expected = {archive_name(name) for name in volumes}
    if data.get("bound_attachments", 0) or BOUND_ARCHIVE in data["files"]:
        expected.add(BOUND_ARCHIVE)
    if expected != set(data["files"]):
        raise ValueError("Missing or unexpected backup archive")
    for name, key in data["files"].items():
        if digest(snap / name) != key:
            raise ValueError("Backup checksum mismatch")
    blobs = store / "blobs"
    object_dir = Path("/volumes/object-data")
    objects = json.loads((snap / archive_name("object-data")).read_text(encoding="utf8"))
    validate_objects(object_dir, objects, blobs)
    bound_dir = Path("/mnt/bind")
    for name in volumes:
        dest = Path("/volumes") / name
        if any(dest.iterdir()):
            raise ValueError("Restore needs new empty volumes")
    if BOUND_ARCHIVE in expected:
        restore_bound(bound_dir, snap / BOUND_ARCHIVE, blobs)
    for name in volumes:
        dest = Path("/volumes") / name
        if name == "object-data":
            restore_objects(dest, objects, blobs)
        else:
            with tarfile.open(snap / (name + ".tar.gz"), "r:gz") as tar:
                # Snapshots are operator-controlled physical backups, including PG ownership.
                for entry in tar.getmembers():
                    if not (dest / entry.name).resolve().is_relative_to(dest) or not (entry.isfile() or entry.isdir()):
                        raise ValueError("Unsupported entry in physical snapshot")
                tar.extractall(dest, filter="fully_trusted", numeric_owner=True)
    if target := os.getenv('RECOVERY_TARGET'):
        from datetime import datetime
        stamp = datetime.fromisoformat(target).isoformat()
        pg = Path('/volumes/pg-data')
        with (pg / 'postgresql.auto.conf').open('a') as config:
            config.write("\nrestore_command = 'cp /wal/%f %p'\n"
                         f"recovery_target_time = '{stamp}'\nrecovery_target_action = 'promote'\n")
        signal = pg / 'recovery.signal'
        signal.touch()
        os.chown(signal, pg.stat().st_uid, pg.stat().st_gid)
    return {"volumes": volumes, "bound_attachments": data.get("bound_attachments"),
            "includes_redis": "redis-data" in volumes}


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    print(json.dumps(main(sys.argv[1])), flush=True)
