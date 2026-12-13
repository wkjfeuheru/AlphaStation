"""Immutable UTF-8 JSONL segments; callers fence manifest publication in storage."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
from uuid import UUID

from finance_multiagent.harness.runtime.session_logs import encode
from finance_multiagent.shared.errors import DomainError


class FileSessionLogs:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def directory(self, workspace, stream):
        path = self.root / str(UUID(str(workspace))) / str(UUID(str(stream)))
        self.root.mkdir(parents=True,exist_ok=True,mode=0o700)
        for directory in (path.parent,path):
            if directory.is_symlink():
                raise ValueError('log_path_escape')
            directory.mkdir(exist_ok=True,mode=0o700)
        if not path.resolve().is_relative_to(self.root) or any(p.is_symlink() for p in (path, path.parent)):
            raise ValueError("log_path_escape")
        return path

    @staticmethod
    def _sync(directory):
        if os.name != "nt":
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def _write(self, path, body, *, immutable):
        if path.is_symlink():
            raise ValueError("log_path_escape")
        fd, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            if immutable:
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    if path.read_bytes() != body:
                        raise DomainError("log_corrupt", "log_corrupt: immutable segment differs")
            else:
                os.replace(temporary, path)
            self._sync(path.parent)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def write(self, workspace, stream, events):
        directory = self.directory(workspace, stream)
        seqs = [e["seq"] for e in events]
        if not seqs or seqs != list(range(seqs[0], seqs[-1] + 1)):
            raise ValueError("log_sequence_gap")
        body = b"".join(encode(event) + b"\n" for event in events)
        sha = hashlib.sha256(body).hexdigest()
        name = f"events-{seqs[0]:012d}-{seqs[-1]:012d}-{sha}.jsonl"
        self._write(directory / name, body, immutable=True)
        return {"file": name, "sha256": sha, "first": seqs[0], "last": seqs[-1], "bytes": len(body)}

    def read(self, workspace, stream, part):
        name = part["file"]
        if Path(name).name != name or not name.startswith("events-") or not name.endswith(".jsonl"):
            raise ValueError("log_path_escape")
        path = self.directory(workspace, stream) / name
        try:
            if path.is_symlink():
                raise ValueError("symlink")
            body = path.read_bytes()
            if hashlib.sha256(body).hexdigest() != part["sha256"] or not body.endswith(b"\n"):
                raise ValueError("hash")
            events = [json.loads(line) for line in body.splitlines()]
            if [e["seq"] for e in events] != list(range(part["first"], part["last"] + 1)):
                raise ValueError("sequence")
            return events
        except (OSError, ValueError, KeyError) as error:
            raise DomainError("log_corrupt", "log_corrupt: missing or invalid segment") from error

    def manifest(self, workspace, stream, parts):
        previous = 0
        for part in parts:
            if part["first"] != previous + 1:
                raise ValueError("log_sequence_gap")
            previous = part["last"]
        self._write(self.directory(workspace, stream) / "manifest.json",
                    encode({"schema_version": 1, "last_seq": previous, "parts": parts}), immutable=False)
