from pathlib import PurePosixPath

import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.infrastructure.filesystem.uploads import FileStore
from finance_multiagent.application.workspaces.roots import RootPolicy
from finance_multiagent.application.workspaces.roots import occupied_bind_paths
from finance_multiagent.application.workspaces.roots import validate_bind_root


class MemoryFS:
    def __init__(self, directories, writable, mounts, links=None):
        self.directories = {self._norm(path) for path in directories}
        self.writable = {self._norm(path) for path in writable}
        self.mounts = tuple(self._norm(path) for path in mounts)
        self.links = {self._norm(source): self._norm(target) for source, target in (links or {}).items()}

    def _norm(self, path):
        return str(PurePosixPath(path))

    def resolve(self, path):
        current = PurePosixPath(path)
        if not current.is_absolute():
            raise DomainError("workspace_root_invalid", "工作区目录必须是绝对路径")
        parts = []
        for part in current.parts:
            if part == "..":
                if parts:
                    parts.pop()
            elif part != ".":
                parts.append(part)
        resolved = str(PurePosixPath(*parts) if parts else "/")
        return self.links.get(resolved, resolved)

    def is_dir(self, path):
        return self._norm(path) in self.directories

    def is_writable(self, path):
        return self._norm(path) in self.writable

    def mount_points(self):
        return self.mounts


POLICY = RootPolicy(data_root="/workspaces", bind_roots=("/mnt/bind", "/mnt/readonly"))


def valid_fs():
    return MemoryFS(
        directories=["/mnt/bind", "/mnt/bind/ok", "/mnt/readonly", "/workspaces", "/workspaces/other"],
        writable=["/mnt/bind", "/mnt/bind/ok"],
        mounts=["/mnt/bind", "/mnt/readonly", "/workspaces"],
    )


def test_bound_path_must_be_mounted_writable_and_isolated():
    path = validate_bind_root("/mnt/bind/ok", policy=POLICY, occupied=(), fs=valid_fs())
    assert path == "/mnt/bind/ok"


def test_relative_path_is_rejected():
    with pytest.raises(DomainError) as error:
        validate_bind_root("mnt/bind/ok", policy=POLICY, occupied=(), fs=valid_fs())
    assert error.value.code == "workspace_root_invalid"


@pytest.mark.parametrize("path,reason", [
    ("/opt/secret", "not_mounted"),
    ("/mnt/readonly", "not_writable"),
    ("/mnt/bind/missing", "not_directory"),
    ("/workspaces/other", "breaks_isolation"),
    ("/mnt/bind/ok", "breaks_isolation"),
])
def test_invalid_bind_paths_are_classified(path, reason):
    occupied = ("/mnt/bind/ok", "/workspaces/other")
    with pytest.raises(DomainError) as error:
        validate_bind_root(path, policy=POLICY, occupied=occupied, fs=valid_fs())
    assert error.value.code == "workspace_root_invalid"
    assert error.value.details["reason"] == reason


def test_parent_of_another_workspace_breaks_isolation():
    with pytest.raises(DomainError) as error:
        validate_bind_root("/mnt/bind", policy=POLICY, occupied=("/mnt/bind/ok",), fs=valid_fs())
    assert error.value.details["reason"] == "breaks_isolation"


def test_storage_uri_resolves_to_workspace_root():
    uri = "/mnt/bind/ok/memos/.store/11111111-1111-7111-8111-111111111111"
    assert FileStore().root_from_uri(uri) == "/mnt/bind/ok"


def test_unrecognized_storage_uri_is_ignored_for_occupancy():
    assert occupied_bind_paths(["/mnt/bind/next"], ["/tmp/x"]) == ("/mnt/bind/next",)


def test_historical_file_store_keeps_old_root_occupied():
    paths = occupied_bind_paths(
        ["/mnt/bind/next"],
        ["/mnt/bind/ok/memos/.store/11111111-1111-7111-8111-111111111111"],
    )
    assert paths == ("/mnt/bind/next", "/mnt/bind/ok")


def test_other_workspace_cannot_bind_historical_file_root():
    occupied = occupied_bind_paths(
        ["/mnt/bind/next"],
        ["/mnt/bind/ok/memos/.store/11111111-1111-7111-8111-111111111111"],
    )
    with pytest.raises(DomainError) as error:
        validate_bind_root("/mnt/bind/ok", policy=POLICY, occupied=occupied, fs=valid_fs())
    assert error.value.details["reason"] == "breaks_isolation"


def test_symlink_escape_out_of_bind_root_is_rejected():
    fs = MemoryFS(
        directories=["/mnt/bind", "/etc/shadow-dir"],
        writable=["/etc/shadow-dir"],
        mounts=["/mnt/bind"],
        links={"/mnt/bind/escape": "/etc/shadow-dir"},
    )
    with pytest.raises(DomainError) as error:
        validate_bind_root("/mnt/bind/escape", policy=POLICY, occupied=(), fs=fs)
    assert error.value.details["reason"] == "not_mounted"
