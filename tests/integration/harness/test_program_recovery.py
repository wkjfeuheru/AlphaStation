"""Offline reconstruction of a historical pre-launch reservation failure."""
from datetime import timedelta
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from finance_multiagent.application.accounts.auth import actor_id
from finance_multiagent.application.requests import RequestMetadata
from finance_multiagent.application.research import requests, root_state
from finance_multiagent.harness.capabilities.ptc.runtime import program_identity
from finance_multiagent.infrastructure.persistence import tool_receipts
from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount, PlanRun, ToolInvocation
from finance_multiagent.infrastructure.persistence.models.memory_generation import SessionLogEntry
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated database required")


@pytest.fixture
def interrupted(factory, planned, monkeypatch, tmp_path):
    monkeypatch.setenv("FMA_SESSION_LOG_ENABLED", "1")
    with factory() as s:
        plan = root_state.locked(s, planned)
        actor = s.get(Workspace, plan.workspace_id).owner_id
        owner = root_state.claim(s, planned)
        run = s.get(PlanRun, owner["run_id"])
        namespace = f"plan:{plan.id}:planner:1"
        key = namespace + ":6:call_001"
        call, _ = tool_receipts.begin(s, plan, run, program_identity(namespace, key), "execute_code", {})
        event = root_state.emit(s, planned, "harness.transcript.tool_result", {
            "call_id": key, "tool": "execute_code", "run_id": str(run.id),
            "_log": {"result": {"status": "error", "error": "sandbox_capacity"}}})
        run.lease_expires_at = now() - timedelta(seconds=1)
        s.flush()
        root_state.recover(s, planned)
        s.commit()
    public = encode_id("pl", planned)
    marker = actor_id.set(actor)
    try:
        yield SimpleNamespace(plan=planned, public=public, call=call.id, event=event.id,
                              version=str(plan.plan_version), body={"invocation_ids": [str(call.id)]},
                              request=RequestMetadata("test", f"/plans/{public}/ptc-reconciliation"))
    finally:
        actor_id.reset(marker)
        from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
        from finance_multiagent.infrastructure.persistence import session_logs
        store = FileSessionLogs(tmp_path)
        while session_logs.archive_one(factory, store):
            pass


def test_confirmation_is_atomic_and_replay_does_not_settle_twice(factory, interrupted):
    case = interrupted
    with factory() as s:
        preview = requests.ptc_reconciliation(case.public, s)
        assert preview["items"][0]["invocation_id"] == str(case.call)
        assert s.get(ToolInvocation, case.call).status == "unknown"
    for version, ids in [("0", [str(case.call)]), (case.version, [str(case.call), str(uuid4())])]:
        with factory() as s, pytest.raises(DomainError):
            requests.reconcile_ptc(case.public, case.request, {"invocation_ids": ids}, "invalid", version, s)
    for _ in range(2):
        with factory() as s:
            result = requests.reconcile_ptc(case.public, case.request, case.body, "manual", case.version, s)
            assert result["items"][0]["previous_status"] == "unknown"
            assert result["execution_status"] == "WAITING"
    with factory() as s:
        call = s.get(ToolInvocation, case.call)
        assert (call.status, call.error) == ("failed", "sandbox_capacity")
        account = s.get(BudgetAccount, (case.plan, "tool_calls"))
        assert (account.spent, account.held) == (1, 0)
        events = list(s.scalars(select(PlanEvent).where(
            PlanEvent.plan_id == case.plan, PlanEvent.type == "invocation.reconciled")))
        assert len(events) == 1 and events[0].payload["event_id"] == str(case.event)


@pytest.mark.parametrize("change", ["result", "call", "run", "evidence", "ticket", "actor"])
def test_no_proof_no_settlement(factory, interrupted, change, monkeypatch):
    case = interrupted
    with factory() as s:
        entry = s.get(SessionLogEntry, case.event)
        if change == "evidence":
            s.delete(entry)
        elif change == "actor":
            monkeypatch.setattr(requests, "current_user", lambda *_: SimpleNamespace(id=uuid4()))
        elif change == "ticket":
            from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
            original = s.scalar

            def existing_ticket(stmt, *args, **kwargs):
                if stmt.column_descriptions[0].get("entity") is SandboxExecution:
                    return uuid4()
                return original(stmt, *args, **kwargs)

            monkeypatch.setattr(s, "scalar", existing_ticket)
        else:
            patch = {"result": {"status": "error", "error": "unknown_outcome"}} if change == "result" else {
                change + "_id": str(uuid4())}
            entry.body = {**entry.body, "payload": {**entry.body["payload"], **patch}}
        s.flush()
        with pytest.raises(DomainError):
            requests.reconcile_ptc(case.public, case.request, case.body, "refuse", case.version, s)
        assert s.get(ToolInvocation, case.call).status == "unknown"
        assert s.get(BudgetAccount, (case.plan, "tool_calls")).held == 1
