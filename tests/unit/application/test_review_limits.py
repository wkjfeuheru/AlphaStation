from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from finance_multiagent.shared.errors import DomainError


@pytest.mark.parametrize('scope', ['root', 'task', 'chat'])
def test_expanded_research_budget_does_not_use_chat_limit(monkeypatch, scope):
    from finance_multiagent.application.operations import model_budget as budget
    from finance_multiagent.application.research import budget as execution_budget
    from finance_multiagent.harness.runtime import ownership as execution_context
    from finance_multiagent.application.research import root_state as root_execution
    session = Mock()
    session.get.return_value = NS(turn_limit_cny=Decimal('2'))
    monkeypatch.setattr(budget, 'session_factory', lambda: lambda: nullcontext(session))
    monkeypatch.setattr(budget, 'require_tier', lambda _: {'price_per_mtok': '1000', 'model_name': 'test'})
    from finance_multiagent.application.research import agent_tools as subagent_tools
    monkeypatch.setattr(execution_context, 'owner_columns', lambda *_: {
        'plan_run_id': uuid4() if scope == 'root' else None, 'task_run_id': uuid4() if scope == 'task' else None})
    monkeypatch.setattr(root_execution, 'guard', lambda *_: (NS(), None))
    monkeypatch.setattr(subagent_tools, 'task_scope', lambda *_: (NS(), None, None, None, None, None))
    monkeypatch.setattr(execution_budget, 'check_time', lambda *_: None)
    held = []
    monkeypatch.setattr(execution_budget, 'hold', lambda s, p, dimension, key, amount, **kw: held.append((dimension, amount)))
    marker = execution_context.TASK_OWNER.set({'test': True} if scope == 'task' else None)
    try:
        model = budget.ModelBudget(uuid4(), 'main', plan_id=uuid4())
    finally:
        execution_context.TASK_OWNER.reset(marker)
    monkeypatch.setattr(model.store, '_spent', lambda *_: Decimal('3'))
    monkeypatch.setattr(model.store, '_held', lambda *_: Decimal('0'))
    if scope != 'chat':
        model.reserve(uuid4(), 'standard', 500, 500)
        assert held == [('tokens', 1000), ('cost_cny', Decimal('1'))]
        assert session.commit.called
    else:
        with pytest.raises(DomainError, match='预算'):
            model.reserve(uuid4(), 'standard', 500, 500)


@pytest.mark.parametrize('revocation', ['disabled', 'ownership', 'missing'])
def test_automation_rechecks_current_owner_before_work_and_publication(revocation):
    from finance_multiagent.application.automations import runs
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    session = Mock()
    owner = NS(id=uuid4(), role='member', status='disabled' if revocation == 'disabled' else 'active')
    workspace = NS(owner_id=uuid4() if revocation == 'ownership' else owner.id, status='active')
    row = NS(owner_id=owner.id, workspace_id=uuid4())
    session.get.side_effect = lambda cls, *a, **kw: workspace if cls is Workspace else (None if revocation == 'missing' else owner)
    assert not runs.authorized(session, row)


@pytest.mark.parametrize('method,path,payload', [
    ('post', '/workspaces', {'name': 123}),
    ('post', '/workspaces', {'name': 'valid', 'goal': []}),
    ('post', '/workspaces', {'name': 'valid', 'root_path': 12}),
    ('patch', '/workspaces/ws_test', {'name': []}),
    ('patch', '/workspaces/ws_test', {'goal': {}}),
    ('patch', '/workspaces/ws_test', {'pinned': 'false'}),
    ('patch', '/workspaces/ws_test', {'turn_limit_cny': 'NaN'}),
    ('patch', '/workspaces/ws_test', {'turn_limit_cny': '1e30'}),
    ('put', '/workspaces/ws_test/root', {'root_path': []}),
])
def test_invalid_workspace_payload_is_rejected_before_service(monkeypatch, method, path, payload):
    from finance_multiagent.application.api import workspaces
    app = FastAPI()
    app.include_router(workspaces.router)
    app.dependency_overrides[workspaces.db_session] = lambda: None
    def unexpected(*a, **kw):
        raise AssertionError('invalid input reached service')
    for name in ('create_workspace', 'patch_workspace', 'bind_root'):
        monkeypatch.setattr(workspaces.workspace_service, name, unexpected)
    response = getattr(TestClient(app, raise_server_exceptions=False), method)('/api/v1'+path, json=payload)
    assert response.status_code == 422
