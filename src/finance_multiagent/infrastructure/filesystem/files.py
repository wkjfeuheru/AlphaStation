"""Workspace-relative file operations shared by all agent roles."""
import base64
import hashlib
import json
import mimetypes
import os
from pathlib import Path, PurePosixPath
import stat
from contextlib import contextmanager
from uuid import uuid4

from finance_multiagent.shared.errors import DomainError

FILE_BYTES = 8 * 1024 * 1024
TREE_BYTES = 64 * 1024 * 1024
MAX_FILES = 2000


def sha(payload):
    return hashlib.sha256(payload).hexdigest()


from finance_multiagent.shared.paths import relative_path


def atomic_write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(".fma-tmp-" + uuid4().hex)
    try:
        with temporary.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def secure_parent(path, *, create=False):
    """Linux deployment: open every ancestor without following links.

    Windows is supported for offline tests; the deployed filesystem boundary is
    Linux (the worker and Broker both run in containers).
    """
    if os.name != "posix":
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        yield None
        return
    descriptor = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in path.parts[1:-1]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
            following = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = following
        yield descriptor
    finally:
        os.close(descriptor)


def project_write(path, payload):
    if os.name != "posix":
        return atomic_write(path, payload)
    with secure_parent(path, create=True) as parent:
        temporary = ".fma-tmp-" + uuid4().hex
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path.name, src_dir_fd=parent, dst_dir_fd=parent)
            os.fsync(parent)
        finally:
            try:
                os.unlink(temporary, dir_fd=parent)
            except FileNotFoundError:
                pass


class ProjectFiles:
    """Caller holds the workspace lock, including during snapshot publication.

    Internal journals are outside the model-visible tree. A pending journal blocks
    new mutations until recovery finishes; retries never rerun a shell command.
    """

    def __init__(self, root, *, journal_root=None):
        self.root = Path(root).absolute()
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.resolve() != self.root:
            raise DomainError("permission_denied", "工作区根目录不能包含符号链接")
        self.journals = Path(journal_root) if journal_root else self.root / ".fma-journal"

    def path(self, value):
        relative = relative_path(value)
        current = self.root
        for part in PurePosixPath(relative).parts:
            current = current / part
            if current.is_symlink() or current.is_junction():
                raise DomainError("permission_denied", "不能访问符号链接或目录联接")
        if current.resolve() != current.absolute() or not current.is_relative_to(self.root):
            raise DomainError("permission_denied", "文件路径越界")
        return current

    def bytes(self, value):
        path = self.path(value)
        try:
            with secure_parent(path) as parent:
                descriptor = os.open(path.name if parent is not None else path,
                                     os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
                                     dir_fd=parent)
        except FileNotFoundError as exc:
            raise DomainError("not_found", "文件不存在") from exc
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise DomainError("permission_denied", "只能访问普通单链接文件")
            if before.st_size > FILE_BYTES:
                raise DomainError("payload_too_large", "文件超过 8 MiB 上限")
            payload = stream.read(FILE_BYTES + 1)
            after = os.fstat(stream.fileno())
            if len(payload) > FILE_BYTES or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise DomainError("conflict", "读取期间文件发生变化")
            return payload

    def read(self, path, offset=0, limit=12000):
        if offset < 0 or not 1 <= limit <= 24000:
            raise DomainError("invalid_argument", "读取范围无效")
        payload = self.bytes(path)
        result = {"path": relative_path(path), "sha256": sha(payload), "size_bytes": len(payload),
                  "mime": mimetypes.guess_type(path)[0] or "application/octet-stream"}
        try:
            if b"\x00" in payload:
                raise UnicodeError()
            text = payload.decode("utf-8-sig")
        except UnicodeError:
            return {**result, "binary": True}
        end = min(offset + limit, len(text))
        return {**result, "binary": False, "text": text[offset:end], "offset": offset,
                "next_offset": end if end < len(text) else None, "truncated": end < len(text)}

    def write(self, path, content, expected_sha256=None):
        payload = content.encode("utf-8")
        if len(payload) > FILE_BYTES:
            raise DomainError("payload_too_large", "写入内容超过 8 MiB 上限")
        destination = self.path(path)
        if destination.exists():
            if not expected_sha256 or sha(self.bytes(path)) != expected_sha256:
                raise DomainError("conflict", "覆盖文件需要匹配当前版本哈希")
        elif expected_sha256 is not None:
            raise DomainError("conflict", "预期版本不存在")
        project_write(destination, payload)
        return {"path": relative_path(path), "sha256": sha(payload), "size_bytes": len(payload)}

    def edit(self, path, replacements, expected_sha256):
        payload = self.bytes(path)
        if sha(payload) != expected_sha256:
            raise DomainError("conflict", "文件版本已变化，请重新读取")
        try:
            text = payload.decode("utf-8")
        except UnicodeError as exc:
            raise DomainError("unsupported_media_type", "edit 仅支持 UTF-8 文本") from exc
        if not replacements or len(replacements) > 50:
            raise DomainError("invalid_argument", "需要 1 至 50 项替换")
        for item in replacements:
            old, new = item["old"], item["new"]
            if not old or text.count(old) != 1:
                raise DomainError("conflict", "替换内容必须精确且唯一匹配")
            text = text.replace(old, new, 1)
        return self.write(path, text, expected_sha256)

    def snapshot(self):
        files, size = {}, 0
        for directory, folders, names in os.walk(self.root, followlinks=False):
            folders[:] = sorted(p for p in folders if not p.startswith(".fma-") and p != ".store")
            for name in folders + names:
                if name.startswith(".fma-"):
                    continue
                path = Path(directory) / name
                relative = path.relative_to(self.root).as_posix()
                self.path(relative)
                if path.is_dir():
                    continue
                data = self.bytes(relative)
                size += len(data)
                if size > TREE_BYTES or len(files) >= MAX_FILES:
                    raise DomainError("payload_too_large", "工作区快照超过 64 MiB 或 2000 文件上限")
                files[relative] = data
        return files

    def publish(self, before, after, identity):
        signature = sha(json.dumps({"before": {k: sha(v) for k, v in before.items()},
                                   "after": {k: sha(v) for k, v in after.items()}}, sort_keys=True).encode())
        journal = self.journals / (sha(identity.encode()) + ".json")
        if journal.exists():
            stored = json.loads(journal.read_text(encoding="utf-8"))
            if stored["signature"] != signature:
                raise DomainError("idempotency_conflict", "相同发布调用的内容发生变化")
            if stored["status"] == "complete":
                return stored["changes"]
            if stored["status"] == "aborted":
                raise DomainError("execution_interrupted", "中断的文件发布已回滚")
            return self._apply(journal, stored)
        if self.snapshot() != before:
            raise DomainError("conflict", "执行期间工作区内容发生变化，未回写任何文件")
        if len(after) > MAX_FILES or sum(map(len, after.values())) > TREE_BYTES:
            raise DomainError("payload_too_large", "沙箱文件输出超过上限")
        changes = []
        for path in sorted(before.keys() | after.keys()):
            self.path(path)
            if path in after and len(after[path]) > FILE_BYTES:
                raise DomainError("payload_too_large", "输出文件超过 8 MiB 上限")
            if before.get(path) != after.get(path):
                changes.append({"path": path, "before_sha256": sha(before[path]) if path in before else None,
                                "sha256": sha(after[path]) if path in after else None})
        stored = {"signature": signature, "status": "pending", "changes": changes,
                  "files": {c["path"]: base64.b64encode(after[c["path"]]).decode() for c in changes if c["sha256"]}}
        atomic_write(journal, json.dumps(stored).encode())
        return self._apply(journal, stored)

    def _apply(self, journal, stored):
        # Replay only files matching either the preimage or intended postimage.
        for change in stored["changes"]:
            path = self.path(change["path"])
            current = sha(self.bytes(change["path"])) if path.is_file() else None
            if current not in (change["before_sha256"], change["sha256"]):
                raise DomainError("conflict", "恢复回写时文件被外部修改")
        for change in sorted(stored["changes"], key=lambda c: (c["sha256"] is not None, -c["path"].count("/"))):
            path = self.path(change["path"])
            if change["sha256"] is None:
                if path.exists() and not path.is_dir():
                    with secure_parent(path) as parent:
                        try:
                            os.unlink(path.name if parent is not None else path, dir_fd=parent)
                        except FileNotFoundError:
                            pass
            else:
                if path.is_dir():
                    # Only remove empty directories; never recursively delete an
                    # unexpected external file during recovery.
                    for directory, _, _ in os.walk(path, topdown=False, followlinks=False):
                        candidate = self.path(Path(directory).relative_to(self.root).as_posix())
                        with secure_parent(candidate) as parent:
                            os.rmdir(candidate.name if parent is not None else candidate, dir_fd=parent)
                project_write(path, base64.b64decode(stored["files"][change["path"]], validate=True))
        stored["status"] = "complete"
        atomic_write(journal, json.dumps(stored).encode())
        return stored["changes"]

    def recover(self):
        for journal in sorted(self.journals.glob("*.json")):
            stored = json.loads(journal.read_text(encoding="utf-8"))
            if stored["status"] == "pending":
                self._apply(journal, stored)

    def abort(self, before, after, identity):
        """Roll back only this call's edits; retain unrelated external changes."""
        journal = self.journals / (sha(identity.encode()) + ".json")
        if not journal.exists():
            return
        original = json.loads(journal.read_text(encoding="utf-8"))
        if original["status"] == "aborted":
            return
        rollback = self.journals / (sha((identity + ":rollback").encode()) + ".json")
        if rollback.exists():
            saved = json.loads(rollback.read_text(encoding="utf-8"))
            if saved["status"] == "pending":
                self._apply(rollback, saved)
        else:
            current = self.snapshot()
            restored = dict(current)
            for change in original["changes"]:
                path = change["path"]
                actual = sha(current[path]) if path in current else None
                if actual not in (change["before_sha256"], change["sha256"]):
                    raise DomainError("conflict", "中断发布的文件已被外部修改，不能自动回滚")
                if path in before:
                    restored[path] = before[path]
                else:
                    restored.pop(path, None)
            self.publish(current, restored, identity + ":rollback")
        original["status"] = "aborted"
        atomic_write(journal, json.dumps(original).encode())
