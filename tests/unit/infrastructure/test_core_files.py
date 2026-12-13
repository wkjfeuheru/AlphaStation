import hashlib

import pytest

from finance_multiagent.shared.errors import DomainError


def filesystem(root):
    from finance_multiagent.infrastructure.filesystem import files as core_files
    assert hasattr(core_files, "ProjectFiles"), "workspace file operations are missing"
    return core_files.ProjectFiles(root)


def test_create_read_edit_and_stale_overwrite(tmp_path):
    fs = filesystem(tmp_path)
    created = fs.write("研究/notes.txt", "alpha\nbeta\n")
    assert fs.read("研究/notes.txt", offset=6, limit=4)["text"] == "beta"
    changed = fs.edit("研究/notes.txt", [{"old": "beta", "new": "gamma"}], created["sha256"])
    assert (tmp_path / "研究/notes.txt").read_text(encoding="utf-8") == "alpha\ngamma\n"
    assert changed["sha256"] == hashlib.sha256(b"alpha\ngamma\n").hexdigest()
    with pytest.raises(DomainError, match="版本"):
        fs.write("研究/notes.txt", "lost update", created["sha256"])
    with pytest.raises(DomainError):
        fs.write("研究/notes.txt", "blind overwrite")


def test_edit_is_all_or_nothing_and_rejects_ambiguous_matches(tmp_path):
    fs = filesystem(tmp_path)
    created = fs.write("a.txt", "x x y")
    for replacements in ([{"old": "x", "new": "z"}],
                         [{"old": "y", "new": "z"}, {"old": "missing", "new": "q"}]):
        with pytest.raises(DomainError):
            fs.edit("a.txt", replacements, created["sha256"])
        assert fs.read("a.txt")["text"] == "x x y"


@pytest.mark.parametrize("path", ["../escape", "/etc/passwd", "C:/secret", "a/../../b", "memos/.store/id", ".fma-private/x"])
def test_paths_cannot_escape_or_change_managed_storage(tmp_path, path):
    fs = filesystem(tmp_path)
    with pytest.raises(DomainError):
        fs.write(path, "bad")


def test_snapshot_detects_external_changes_before_any_publication(tmp_path):
    fs = filesystem(tmp_path)
    fs.write("a.txt", "before")
    before = fs.snapshot()
    (tmp_path / "a.txt").write_text("external", encoding="utf-8")
    with pytest.raises(DomainError):
        fs.publish(before, {"a.txt": b"after", "b.txt": b"new"}, "call-1")
    assert not (tmp_path / "b.txt").exists()
    assert (tmp_path / "a.txt").read_text() == "external"


def test_snapshot_publication_records_replay_and_deletions(tmp_path):
    fs = filesystem(tmp_path)
    fs.write("a.txt", "before")
    before = fs.snapshot()
    result = fs.publish(before, {"b.txt": b"after"}, "call-2")
    assert not (tmp_path / "a.txt").exists()
    assert (tmp_path / "b.txt").read_bytes() == b"after"
    assert fs.publish(before, {"b.txt": b"after"}, "call-2") == result


def test_binary_read_does_not_decode_as_fake_text(tmp_path):
    (tmp_path / "file.bin").write_bytes(b"\x00\xff\xfe")
    result = filesystem(tmp_path).read("file.bin")
    assert result["binary"] is True
    assert "text" not in result


def test_publication_can_replace_directory_with_file_and_back(tmp_path):
    fs = filesystem(tmp_path)
    fs.write("a/b", "old")
    fs.publish(fs.snapshot(), {"a": b"new"}, "replace-directory")
    assert (tmp_path / "a").read_bytes() == b"new"
    fs.publish(fs.snapshot(), {"a/b": b"again"}, "replace-file")
    assert (tmp_path / "a/b").read_bytes() == b"again"


@pytest.mark.skipif(__import__("os").name != "posix", reason="production Linux descriptor-relative I/O")
def test_parent_swap_after_validation_cannot_escape(tmp_path, monkeypatch):
    fs = filesystem(tmp_path / "root")
    fs.write("folder/a", "original")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a").write_text("secret")
    real_path = fs.path
    def swapped(value):
        result = real_path(value)
        (fs.root / "folder").rename(fs.root / "moved")
        (fs.root / "folder").symlink_to(outside, target_is_directory=True)
        return result
    monkeypatch.setattr(fs, "path", swapped)
    with pytest.raises((DomainError, OSError)):
        fs.write("folder/a", "overwrite", hashlib.sha256(b"original").hexdigest())
    assert (outside / "a").read_text() == "secret"
