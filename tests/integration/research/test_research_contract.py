"""Research requirements on real PostgreSQL; model extraction is an explicit fixture."""
import os
from uuid import UUID

import pytest
from sqlalchemy import select

from finance_multiagent.shared.errors import DomainError

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated PostgreSQL required")


def test_prepare_updates_versions_without_model_call_under_lock(factory, planned, monkeypatch):
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import User
    from finance_multiagent.application.research.contracts import extraction
    from finance_multiagent.application.research.contracts import state
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.research import controls as research_controls
    calls = []

    def model(sources, contract, **kwargs):
        with factory() as probe:
            probe.scalar(select(Plan).where(Plan.id == planned).with_for_update(nowait=True))
        calls.append(dict(sources))
        source = next(iter(sources))
        replacing = bool(contract["exact_constraints"])
        return {"narrative_summary": "基金筛选", "ambiguities": [], "operations": [{
            "action": "replace" if replacing else "add",
            "target_id": contract["exact_constraints"][0]["id"] if replacing else None,
            "source_id": source, "quote": sources[source], "constraint": {
                "field": "规模", "kind": "number", "operator": "gte",
                "values": ["30" if replacing else "50"], "unit": "亿元"}}]}

    monkeypatch.setattr(extraction, "extract_with_model", model)
    with factory() as s:
        plan = s.get(Plan, planned)
        plan.inputs = {**plan.inputs, "question": "规模不低于50亿元"}
        plan.orchestration = {k:v for k,v in plan.orchestration.items() if k != "research_contract"}
        owner = root.claim(s, planned)
        s.commit()
    assert state.prepare(owner)
    assert state.prepare(owner) and len(calls) == 1
    with factory() as s:
        plan, run = root.guard(s, owner)
        first = state.view(plan)
        assert run.resolved_inputs["research_contract"] == state.stamp(plan)
        assert first["exact_constraints"][0]["values"] == ["50"]
        with pytest.raises(DomainError) as blocked:
            root.finish(s, owner, {"summary": "模型声称满足全部条件"})
        assert blocked.value.code == "constraint_blocked"
        root.wait(s, owner, "constraint_blocked")
        actor = s.get(User, UUID(plan.root_spec["initiator_id"]))
        research_controls.submit_supplement(s, plan, actor, {"content": "将规模改为不低于30亿元"})
        s.commit()
    with factory() as s:
        owner = root.claim(s, planned)
        assert owner is not None
        s.commit()
    assert state.prepare(owner)
    with factory() as s:
        plan, _ = root.guard(s, owner)
        current = state.view(plan)
        assert current["revision"] == first["revision"] + 1
        assert current["exact_constraints"][0]["values"] == ["30"]
        assert current["exact_constraints"][0]["id"] == first["exact_constraints"][0]["id"]
        from finance_multiagent.application.research.context import _state
        _, _, payload = _state(s, owner, False)
        assert payload["research_contract"]["exact_constraints"] == current["exact_constraints"]


def test_failed_extraction_parks_and_preserves_source_for_retry(factory, planned, monkeypatch):
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.application.research.contracts import extraction
    from finance_multiagent.application.research.contracts import state
    from finance_multiagent.application.research import root_state as root
    def fail(*args, **kwargs):
        raise TimeoutError()
    monkeypatch.setattr(extraction, "extract_with_model", fail)
    with factory() as s:
        plan = s.get(Plan, planned)
        plan.orchestration = {k:v for k,v in plan.orchestration.items() if k != "research_contract"}
        owner = root.claim(s, planned)
        s.commit()
    assert not state.prepare(owner)
    with factory() as s:
        plan = s.get(Plan, planned)
        assert plan.execution_status == "WAITING"
        assert state.view(plan)["status"] == "unavailable"
        assert not state.view(plan)["processed_sources"]


@pytest.mark.parametrize("mode", ["direct", "planning", "ptc", "hybrid"])
def test_all_completion_modes_recheck_current_evidence_and_contract(factory, planned, monkeypatch, mode):
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.application.research.contracts.model import empty_contract
    from finance_multiagent.application.research.contracts.model import merge
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.application.delivery.results import service as result_delivery
    contract = merge(empty_contract(), {"narrative_summary": "筛选", "ambiguities": [], "operations": [{
        "action": "add", "source_id": "request", "quote": "规模不低于50亿元", "constraint": {
            "field": "规模", "kind": "number", "operator": "gte", "values": ["50"], "unit": "亿元"}}]},
        {"request": "规模不低于50亿元"})
    contract["initialized"] = True
    key = contract["exact_constraints"][0]["id"]
    document = {"summary": "候选 F1", "constraint_revision": contract["revision"], "constraint_hash": contract["hash"],
        "constraint_subjects": ["F1"], "constraint_bindings": [
            {"constraint_id": key, "subject": "F1", "evidence_ref": "ev_fixture", "pointer": "/规模"}]}
    actual = {"value": {"规模": "40"}, "unit": "亿元", "subject": "F1", "missing": []}
    monkeypatch.setattr(result_delivery, "read_evidence", lambda *a, **kw: actual)
    with factory() as s:
        plan = s.get(Plan, planned)
        plan.execution_mode = mode
        from finance_multiagent.application.compat.profiles import from_legacy
        plan.root_spec = {**plan.root_spec, "harness_profile": from_legacy(mode).to_dict()}
        plan.orchestration = {**plan.orchestration, "research_contract": contract}
        owner = root.claim(s, planned)
        s.commit()
    with factory() as s:
        with pytest.raises(DomainError) as error:
            root.finish(s, owner, document)
        assert error.value.code == "constraint_blocked"
        assert error.value.details["checks"][0]["status"] == "violated"
        actual["value"]["规模"] = "60"
        wrong_version = {**document, "constraint_revision": 0}
        with pytest.raises(DomainError):
            root.finish(s, owner, wrong_version)
        actual["missing"] = ["source_authorization"]
        with pytest.raises(DomainError) as error:
            root.finish(s, owner, document)
        assert error.value.details["checks"][0]["status"] == "unverified"
        actual["missing"] = []
        root.finish(s, owner, document)
        s.commit()
        assert s.get(Plan, planned).execution_status == "SUCCEEDED"
