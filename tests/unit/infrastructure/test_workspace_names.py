from types import SimpleNamespace

from finance_multiagent.infrastructure.persistence.workspaces import format_duplicate_workspace_names
from finance_multiagent.infrastructure.persistence.workspaces import is_workspace_name_conflict
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.workspaces.service import raise_name_conflict


class FakeIntegrity(Exception):
    def __init__(self, constraint):
        super().__init__(constraint)
        self.orig = SimpleNamespace(diag=SimpleNamespace(constraint_name=constraint))


def test_duplicate_workspace_names_are_listed_and_not_renamed():
    message = format_duplicate_workspace_names([
        ("茅台跟踪", ["aaa", "bbb"]),
        ("消费", ["ccc", "ddd", "eee"]),
    ])
    assert "茅台跟踪 -> aaa, bbb" in message
    assert "消费 -> ccc, ddd, eee" in message
    assert format_duplicate_workspace_names([]) is None


def test_unique_name_constraint_maps_to_conflict():
    error = FakeIntegrity("uq_workspaces_name")
    assert is_workspace_name_conflict(error)
    try:
        raise_name_conflict(error)
    except DomainError as domain:
        assert domain.code == "conflict"
        assert "同名" in domain.message
        return
    raise AssertionError("unique violation must map to conflict")
