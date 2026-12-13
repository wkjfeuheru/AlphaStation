from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock

import pytest
from finance_multiagent.shared.ids import LOCAL_USER_ID
from finance_multiagent.application.research.memory import _workspace


@pytest.mark.parametrize(
    "local,role,owner,status,workspace_status,allowed",
    [
        (True, "admin", False, "active", "active", False),
        (True, "admin", True, "active", "active", True),
        (False, "member", False, "active", "active", False),
        (False, "member", True, "active", "active", True),
        (False, "admin", False, "active", "active", True),
        (False, "admin", False, "disabled", "active", False),
        (False, "admin", True, "active", "archived", False),
    ],
)
def test_memory_uses_workspace_access_scope(
    local, role, owner, status, workspace_status, allowed
):
    ident = LOCAL_USER_ID if local else uuid4()
    db = Mock()
    db.get.side_effect = [
        SimpleNamespace(id=ident, role=role, status=status),
        SimpleNamespace(owner_id=ident if owner else uuid4(), status=workspace_status),
    ]
    assert _workspace(db, ident, uuid4()) is allowed
