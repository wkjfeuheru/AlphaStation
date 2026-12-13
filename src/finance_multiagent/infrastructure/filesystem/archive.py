"""Bounded file-only archive transport; never extract untrusted tar members."""
import io
import tarfile
from pathlib import PurePosixPath

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.infrastructure.filesystem.files import FILE_BYTES
from finance_multiagent.infrastructure.filesystem.files import TREE_BYTES
from finance_multiagent.infrastructure.filesystem.files import MAX_FILES
from finance_multiagent.shared.paths import relative_path
BASH_ARCHIVE_BYTES = 68 * 1024 * 1024


def pack(files):
    if len(files) > MAX_FILES or sum(map(len, files.values())) > TREE_BYTES:
        raise DomainError("payload_too_large", "工作区快照超过上限")
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for name, data in sorted(files.items()):
            if len(data) > FILE_BYTES:
                raise DomainError("payload_too_large", "单个文件超过上限")
            item = tarfile.TarInfo(relative_path(name))
            item.size, item.mode = len(data), 0o600
            archive.addfile(item, io.BytesIO(data))
    return stream.getvalue()


def unpack(payload):
    if len(payload) > BASH_ARCHIVE_BYTES:
        raise DomainError("payload_too_large", "工作区归档超过上限")
    files, size = {}, 0
    try:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
            for item in archive:
                name = relative_path(item.name)
                size += item.size
                if (not item.isfile() or item.size > FILE_BYTES or item.size < 0 or size > TREE_BYTES
                        or len(files) >= MAX_FILES or name in files):
                    raise DomainError("contract_violation", "沙箱归档含不安全或超限文件")
                files[name] = archive.extractfile(item).read(item.size + 1)
                if len(files[name]) != item.size:
                    raise DomainError("contract_violation", "沙箱归档不完整")
    except (tarfile.TarError, OSError, ValueError) as exc:
        raise DomainError("contract_violation", "沙箱归档无效") from exc
    for name in files:
        if any(parent.as_posix() in files for parent in PurePosixPath(name).parents):
            raise DomainError("contract_violation", "文件与目录路径冲突")
    return files
