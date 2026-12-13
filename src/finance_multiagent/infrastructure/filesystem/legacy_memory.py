"""Read historical workspace memory files and resolve their storage roots."""

import hashlib
import json
import os
import time
from pathlib import Path

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id

LOCK_WAIT = 5
FILES = {"user": "memory.md", "workspace": "memory.md", "agent_md": "agent.md", "thread": "scratchpad.md"}


class _Lock:
    def __init__(self, target: Path):
        self.path = Path(str(target) + ".lock")
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+b")
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                _acquire(self.handle)
                return self
            except OSError:
                if time.monotonic() >= deadline:
                    self.handle.close()
                    self.handle = None
                    raise DomainError("memory_busy", "记忆文件正被写入")
                time.sleep(0.05)

    def __exit__(self, *_exc):
        if self.handle is None:
            return
        try:
            _release(self.handle)
        finally:
            self.handle.close()
            self.handle = None


def _lock(target: Path):
    return _Lock(target)


def _acquire(handle):
    handle.seek(0)
    if handle.read(1) == b"":
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _release(handle):
    handle.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def path_for(root, scope, thread_id=None):
    if scope not in FILES:
        raise DomainError("invalid_argument", "未知记忆作用域")
    if scope == "thread":
        if thread_id is None:
            raise DomainError("invalid_argument", "thread 作用域需要线程")
        return Path(root) / "threads" / encode_id("th", thread_id) / FILES[scope]
    return Path(root) / FILES[scope]


def _meta_path(target: Path):
    return target.with_name(target.name + ".meta.json")


def _load(target: Path):
    if not target.exists():
        return {"version": 0, "sha256": hashlib.sha256(b"").hexdigest(), "content": ""}
    content = target.read_text(encoding="utf-8")
    meta = {}
    extra = _meta_path(target)
    if extra.exists():
        meta = json.loads(extra.read_text(encoding="utf-8"))
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return {"version": int(meta.get("version") or 0), "sha256": digest, "content": content}


def read(*, root, scope, thread_id=None):
    target = path_for(root, scope, thread_id)
    with _lock(target):
        row = _load(target)
    return {"scope": "workspace" if scope == "user" else scope, "path": str(target), **row}


