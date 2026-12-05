from dataclasses import dataclass
from pathlib import PurePosixPath

from ..core.domain import DomainError


@dataclass(frozen=True)
class RootPolicy:
    data_root: str
    bind_roots: tuple[str, ...]


class HostFS:
    def resolve(self, path):
        from pathlib import Path
        return str(Path(path).resolve())

    def is_dir(self, path):
        from pathlib import Path
        return Path(path).is_dir()

    def is_writable(self, path):
        import os
        return os.access(path, os.W_OK | os.X_OK)

    def mount_points(self):
        mounts = []
        try:
            text = open("/proc/self/mountinfo", encoding="utf-8").read()
        except OSError:
            return ()
        for line in text.splitlines():
            if " - " not in line:
                continue
            fields = line.split()
            if len(fields) >= 5:
                mounts.append(fields[4].replace("\\040", " "))
        return tuple(mounts)


def _posix(path):
    return str(PurePosixPath(path))


def _under(child, parent):
    child, parent = PurePosixPath(child), PurePosixPath(parent)
    return child == parent or parent in child.parents


def _invalid(reason, message):
    return DomainError("workspace_root_invalid", message, {"reason": reason})


def validate_bind_root(path, *, policy, occupied, fs=None):
    fs = fs or HostFS()
    if not path or not path.startswith("/"):
        raise _invalid("not_absolute", "工作区目录必须是绝对路径")
    try:
        resolved = _posix(fs.resolve(path))
    except DomainError:
        raise
    except (OSError, ValueError):
        raise _invalid("not_mounted", "目录未挂载或不存在") from None
    data_root = _posix(policy.data_root)
    bind_roots = tuple(_posix(item) for item in policy.bind_roots)
    if _under(resolved, data_root):
        raise _invalid("breaks_isolation", "不能绑定到工作区隔离卷内的路径")
    covering = next((root for root in bind_roots if _under(resolved, root)), None)
    mounts = tuple(_posix(item) for item in fs.mount_points())
    if covering is None or covering not in mounts:
        raise _invalid("not_mounted", "目录未在服务端挂载为可绑定根")
    if not fs.is_dir(resolved):
        raise _invalid("not_directory", "路径不是可写目录")
    if not fs.is_writable(resolved):
        raise _invalid("not_writable", "目录不可写")
    for other in occupied:
        other = _posix(other)
        if resolved == other or _under(resolved, other) or _under(other, resolved):
            raise _invalid("breaks_isolation", "目录与其他工作区重叠")
    return resolved


def default_volume_path(policy, workspace_id):
    return _posix(PurePosixPath(policy.data_root) / str(workspace_id))


def occupied_bind_paths(current_roots, storage_uris=()):
    from finance_multiagent.services.file_store import FileStore
    store = FileStore()
    extras = []
    for uri in storage_uris:
        if not uri:
            continue
        try:
            root = PurePosixPath(store.root_from_uri(uri))
            extras.append(str(root.parent if root.name.startswith(".fma-") else root))
        except ValueError:
            continue
    paths = []
    for item in list(current_roots) + extras:
        path = _posix(item)
        if path not in paths:
            paths.append(path)
    return tuple(paths)
