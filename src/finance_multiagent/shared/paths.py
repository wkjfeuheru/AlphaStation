"""Pure workspace-relative path validation; no filesystem operations."""
from pathlib import PurePosixPath
from .errors import DomainError

def relative_path(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value or "\x00" in value:
        raise DomainError("invalid_argument", "文件路径必须为工作区相对路径")
    path = PurePosixPath(value)
    if path.is_absolute() or any(p in {"..", ".store"} or p.startswith(".fma-") for p in path.parts):
        raise DomainError("permission_denied", "文件路径越界或指向受保护存储")
    if not path.parts or len(value) > 500:
        raise DomainError("invalid_argument", "文件路径无效")
    return path.as_posix()
