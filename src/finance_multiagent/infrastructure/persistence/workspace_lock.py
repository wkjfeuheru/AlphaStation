"""A database-session lock serializes workspace mutations across worker processes."""
from contextlib import contextmanager
import hashlib
import time

from sqlalchemy import text

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.infrastructure.persistence.session import session_factory


@contextmanager
def workspace_lock(workspace_id, *, stop=lambda: False, timeout=300):
    key = int.from_bytes(hashlib.sha256(("core-files:" + str(workspace_id)).encode()).digest()[:8], "big", signed=True)
    with session_factory()() as session:
        connection = session.connection()
        deadline = time.monotonic() + timeout
        acquired = False
        try:
            while not acquired:
                if stop():
                    raise DomainError("cancelled", "文件操作已取消")
                acquired = bool(connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}))
                if not acquired:
                    if time.monotonic() >= deadline:
                        raise DomainError("workspace_busy", "工作区文件变更排队超时", retryable=True)
                    time.sleep(.1)
            yield
        finally:
            if acquired:
                try:
                    connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
                except Exception:
                    # A broken connection must never return to the pool holding a session lock.
                    connection.invalidate()
                    raise
