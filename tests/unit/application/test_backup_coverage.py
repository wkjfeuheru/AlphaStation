from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import hashlib

import pytest


def snapshots():
    path = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists()) / "scripts" / "ops" / "volume_snapshot.py"
    spec = spec_from_file_location("volume_snapshot", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_b10_snapshot_preserves_referenced_bound_files_only(tmp_path, monkeypatch):
    module = snapshots()
    source = tmp_path / "source"
    files = source / "research/memos/.store"
    files.mkdir(parents=True)
    (files / "referenced").write_bytes(b"historical attachment")
    (files / "unrelated").write_bytes(b"other material")
    archive = tmp_path / "bound.json"
    blobs = tmp_path / "blobs"
    relative = "research/memos/.store/referenced"
    checksum = hashlib.sha256(b"historical attachment").hexdigest()
    module.copy_bound(source, archive, blobs, [(relative, checksum)])
    dest = tmp_path / "restored"
    dest.mkdir()
    if not hasattr(module.os, "chown"):
        monkeypatch.setattr(module.os, "chown", lambda *_: None, raising=False)
    module.restore_bound(dest, archive, blobs)
    assert (dest / relative).read_bytes() == b"historical attachment"
    assert not (dest / "research/memos/.store/unrelated").exists()
    with pytest.raises(ValueError, match="empty"):
        module.restore_bound(dest, archive, blobs)


def test_b10_bound_copy_rejects_missing_original(tmp_path):
    with pytest.raises(ValueError, match="missing"):
        snapshots().copy_bound(tmp_path, tmp_path / "bound.json", tmp_path / "blobs",
                               [("research/memos/.store/missing", "0" * 64)])


def test_cleaned_bound_upload_requires_both_receipt_and_absence(tmp_path, monkeypatch):
    module = snapshots()
    present = tmp_path / "soft-deleted"
    present.write_bytes(b"retained")
    sha = hashlib.sha256(present.read_bytes()).hexdigest()
    archive, blobs = tmp_path / "bound.json", tmp_path / "blobs"
    inventory = [(present.name, sha, False), ("removed", "0" * 64, True)]
    assert module.copy_bound(tmp_path, archive, blobs, inventory) == 1
    dest = tmp_path / "restore"
    dest.mkdir()
    monkeypatch.setattr(module.os, "chown", lambda *_: None, raising=False)
    module.restore_bound(dest, archive, blobs)
    assert (dest / present.name).read_bytes() == b"retained"
    assert not (dest / "removed").exists()
    with pytest.raises(ValueError, match="still exists"):
        module.copy_bound(tmp_path, archive, blobs, [(present.name, sha, True)])
