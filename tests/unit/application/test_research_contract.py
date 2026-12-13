from copy import deepcopy

import pytest

from finance_multiagent.shared.errors import DomainError


def proposal(value="50", *, operation="add", target=None, quote=None):
    return {"narrative_summary": "筛选基金", "ambiguities": [], "operations": [{
        "action": operation, "target_id": target, "source_id": "request",
        "quote": quote or f"规模不低于{value}亿元", "constraint": {
            "field": "规模", "kind": "number", "operator": "gte", "values": [value],
            "unit": "亿元", "scope": "each_subject",
        } if operation != "remove" else None,
    }]}


def prepared():
    from finance_multiagent.application.research.contracts.model import merge
    from finance_multiagent.application.research.contracts.model import empty_contract
    return merge(empty_contract(), proposal(), {"request": "筛选规模不低于50亿元的基金"})


def test_preserves_literal_value_source_and_hash_when_summary_changes():
    from finance_multiagent.application.research.contracts.model import merge
    contract = prepared()
    item, = contract["exact_constraints"]
    assert item["values"] == ["50"] and item["unit"] == "亿元"
    assert item["quote"] == "规模不低于50亿元" and item["source_id"] == "request"
    revised = merge(contract, {"narrative_summary": "背景可以缩短", "operations": [], "ambiguities": []}, {})
    assert revised["hash"] == contract["hash"]
    assert revised["revision"] == contract["revision"]


@pytest.mark.parametrize("patch", [
    {"values": ["500"]}, {"unit": "美元"}, {"field": "营业收入"}, {"operator": "lt"},
])
def test_rejects_fabricated_literals_or_reversed_comparison(patch):
    from finance_multiagent.application.research.contracts.model import merge
    from finance_multiagent.application.research.contracts.model import empty_contract
    candidate = proposal()
    candidate["operations"][0]["constraint"].update(patch)
    with pytest.raises(DomainError):
        merge(empty_contract(), candidate, {"request": "规模不低于50亿元"})


def test_conflict_needs_explicit_replacement_and_removal_keeps_history_identity():
    from finance_multiagent.application.research.contracts.model import merge
    original = prepared()
    with pytest.raises(DomainError, match="冲突"):
        merge(original, proposal("30"), {"request": "规模不低于30亿元"})
    key = original["exact_constraints"][0]["id"]
    updated = merge(original, proposal("30", operation="replace", target=key, quote="将规模改为不低于30亿元"),
                    {"request": "将规模改为不低于30亿元"})
    assert updated["exact_constraints"][0]["id"] == key
    assert updated["revision"] == original["revision"] + 1
    assert original["exact_constraints"][0]["values"] == ["50"]
    removed = merge(updated, proposal(operation="remove", target=key, quote="取消规模限制"),
                    {"request": "取消规模限制"})
    assert removed["exact_constraints"] == []


def test_identifier_with_leading_zero_is_not_a_number():
    from finance_multiagent.application.research.contracts.model import merge
    from finance_multiagent.application.research.contracts.model import empty_contract
    candidate = proposal()
    candidate["operations"][0].update(quote="代码为000001", constraint={
        "field": "代码", "kind": "identifier", "operator": "eq", "values": ["000001"]})
    result = merge(empty_contract(), candidate, {"request": "代码为000001"})
    assert result["exact_constraints"][0]["values"] == ["000001"]


def test_constraint_bindings_are_checked_against_raw_evidence_not_model_verdict():
    from finance_multiagent.application.research.contracts.validation import evaluate
    contract = prepared()
    key = contract["exact_constraints"][0]["id"]
    body = {"constraint_revision": contract["revision"], "constraint_hash": contract["hash"],
            "constraint_subjects": ["F1"], "constraint_bindings": [
                {"constraint_id": key, "subject": "F1", "evidence_ref": "ev_test", "pointer": "/规模"}], "claims": []}
    source = {"value": {"规模": "6000000000"}, "unit": "元", "subject": "F1", "missing": []}
    assert evaluate(contract, body, {"ev_test": source})[0]["status"] == "passed"
    source["value"]["规模"] = "4000000000"
    assert evaluate(contract, body, {"ev_test": source})[0]["status"] == "violated"
    assert evaluate(contract, body, {})[0]["status"] == "unverified"
    source["unit"] = None
    assert evaluate(contract, body, {"ev_test": source})[0]["status"] == "unverified"
    source["unit"], source["subject"] = "元", "F2"
    assert evaluate(contract, body, {"ev_test": source})[0]["status"] == "unverified"


def test_stale_result_and_unbound_subject_cannot_pass():
    from finance_multiagent.application.research.contracts.validation import evaluate
    contract = prepared()
    assert evaluate(contract, {}, {})[0]["status"] == "unverified"
    body = {"constraint_revision": contract["revision"], "constraint_hash": contract["hash"],
            "constraint_subjects": ["F1"], "constraint_bindings": [], "claims": []}
    assert evaluate(contract, body, {})[0]["status"] == "unverified"


def test_unresolved_ambiguity_does_not_change_active_constraints():
    from finance_multiagent.application.research.contracts.model import merge
    contract = prepared()
    original = deepcopy(contract)
    with pytest.raises(DomainError, match="澄清"):
        merge(contract, {"narrative_summary": "", "operations": [], "ambiguities": ["今年按哪一时区？"]}, {})
    assert contract == original


def test_extraction_failure_is_not_an_empty_success(monkeypatch):
    from finance_multiagent.application.research.contracts import extraction
    calls = []
    def broken(*args, **kwargs):
        calls.append(1)
        raise TimeoutError()
    monkeypatch.setattr(extraction, "extract_with_model", broken)
    with pytest.raises(DomainError) as error:
        extraction.extract({"request": "规模不低于50亿元"}, prepared(), budget=None)
    assert error.value.code == "constraint_unavailable" and len(calls) == 2


def test_completion_rejects_missing_and_pending_contract(monkeypatch):
    from types import SimpleNamespace
    from finance_multiagent.application.research.contracts import state
    for saved in ({}, {"research_contract": {**prepared(), "status": "clarify"}}):
        plan = SimpleNamespace(orchestration=saved)
        with pytest.raises(DomainError):
            state.require_completion(None, plan, {})


def test_result_schema_carries_constraint_evidence_refs():
    from finance_multiagent.application.delivery.results.quality import ResultBody
    body = ResultBody(summary="样本", constraint_revision=1, constraint_hash="sha256:sample",
        constraint_subjects=["F1"], constraint_bindings=[{
            "constraint_id": "rc_test", "subject": "F1", "evidence_ref": "ev_test", "pointer": "/规模"}])
    assert "ev_test" in body.refs


def test_count_is_verified_result_cardinality_not_a_model_or_provider_count():
    from finance_multiagent.application.research.contracts.model import merge
    from finance_multiagent.application.research.contracts.model import empty_contract
    from finance_multiagent.application.research.contracts.validation import evaluate
    data = proposal()
    data["operations"][0].update(quote="至少2只基金", constraint={
        "field": "数量", "kind": "count", "operator": "gte", "values": ["2"], "scope": "result"})
    contract = merge(empty_contract(), data, {"request": "至少2只基金"})
    key = contract["exact_constraints"][0]["id"]
    body = {"constraint_revision": contract["revision"], "constraint_hash": contract["hash"],
            "constraint_subjects": ["F1", "F2"], "constraint_bindings": [
                {"constraint_id": key, "subject": name, "evidence_ref": name, "pointer": "/代码"}
                for name in ("F1", "F2")], "claims": []}
    sources = {name: {"value": {"代码": name}, "subject": name} for name in ("F1", "F2")}
    assert evaluate(contract, body, sources)[0]["status"] == "passed"
    body["constraint_subjects"] = ["F1"]
    assert evaluate(contract, body, sources)[0]["status"] == "violated"
    sources["F1"]["value"] = {"代码": "wrong"}
    assert evaluate(contract, body, sources)[0]["status"] == "unverified"


def test_date_invalid_at_extraction_and_comparison_preserves_day_boundary():
    from finance_multiagent.application.research.contracts.model import merge
    from finance_multiagent.application.research.contracts.model import empty_contract
    from finance_multiagent.application.research.contracts.validation import compare
    data = proposal()
    data["operations"][0].update(quote="日期不超过2025-02-31", constraint={
        "field": "日期", "kind": "date", "operator": "lte", "values": ["2025-02-31"]})
    with pytest.raises(DomainError):
        merge(empty_contract(), data, {"request": "日期不超过2025-02-31"})
    item = {"kind": "date", "operator": "lte", "values": ["2025年02月28日"]}
    assert compare(item, "2025-02-28", None)
    assert not compare(item, "2025-03-01", None)


def test_opposite_bounds_are_clarified_instead_of_creating_impossible_contract():
    from finance_multiagent.application.research.contracts.model import merge
    data = proposal("30", quote="规模不超过30亿元")
    data["operations"][0]["constraint"]["operator"] = "lte"
    with pytest.raises(DomainError, match="冲突"):
        merge(prepared(), data, {"request": "规模不超过30亿元"})


def test_checkpoint_namespace_changes_only_with_exact_contract():
    from types import SimpleNamespace
    from finance_multiagent.application.research.contracts.state import checkpoint_key
    plan = SimpleNamespace(orchestration={"research_contract": prepared()})
    key = checkpoint_key("plan:test", plan)
    plan.orchestration["research_contract"]["narrative_summary"] = "背景调整"
    assert checkpoint_key("plan:test", plan) == key
    plan.orchestration["research_contract"]["hash"] = "sha256:new-version"
    assert checkpoint_key("plan:test", plan) != key


def test_explicit_threshold_cannot_be_silently_extracted_as_empty(monkeypatch):
    from finance_multiagent.application.research.contracts import extraction
    from finance_multiagent.application.research.contracts.model import empty_contract
    monkeypatch.setattr(extraction, "extract_with_model", lambda *a, **kw: {
        "narrative_summary": "筛选低费率基金", "operations": [], "ambiguities": []})
    with pytest.raises(DomainError) as error:
        extraction.extract({"request": "费率不超过0.5%"}, empty_contract())
    assert error.value.code == "constraint_clarification"


def test_identifier_cannot_be_reclassified_as_a_number():
    from finance_multiagent.application.research.contracts.model import merge
    from finance_multiagent.application.research.contracts.model import empty_contract
    data = proposal()
    data["operations"][0].update(quote="代码为000001", constraint={
        "field": "代码", "kind": "number", "operator": "eq", "values": ["000001"]})
    with pytest.raises(DomainError):
        merge(empty_contract(), data, {"request": "代码为000001"})


def test_compressed_history_does_not_rewrite_mandatory_conditions():
    import json
    from finance_multiagent.harness.core.messages import HumanMessage
    from finance_multiagent.application.research.context import _message
    from finance_multiagent.harness.capabilities.context.history import model_history
    contract = prepared()
    saved = deepcopy(contract)
    history = model_history([HumanMessage("旧背景" * 10000), HumanMessage("继续")], budget=100, shrink=True)
    model_input = [_message({"research_contract": contract}), *history]
    payload = json.loads(model_input[0].content.split("\n", 1)[1])
    assert payload["research_contract"] == saved
    assert model_input[-1].content == "继续" and len(model_input) == 2


def test_subject_pointer_cannot_join_one_entities_name_to_anothers_value():
    from finance_multiagent.application.research.contracts.validation import evaluate
    contract = prepared()
    body = {"constraint_revision": contract["revision"], "constraint_hash": contract["hash"],
        "constraint_subjects": ["F1"], "constraint_bindings": [{
            "constraint_id": contract["exact_constraints"][0]["id"], "subject": "F1", "evidence_ref": "ev_test",
            "pointer": "/rows/0/规模", "subject_pointer": "/rows/1/代码"}]}
    source = {"value": {"rows": [{"代码": "F2", "规模": "60"}, {"代码": "F1", "规模": "30"}]}, "unit": "亿元"}
    assert evaluate(contract, body, {"ev_test": source})[0]["status"] == "unverified"


def test_explicit_structured_requirement_uses_the_submitted_operator():
    import json
    from finance_multiagent.application.research.contracts.model import merge
    from finance_multiagent.application.research.contracts.model import empty_contract
    data = proposal()
    item = data["operations"][0]["constraint"]
    raw = json.dumps({"exact_constraints": [item]}, ensure_ascii=False)
    data["operations"][0].update(source_id="structured_request", quote=raw)
    assert merge(empty_contract(), data, {"structured_request": raw})["exact_constraints"][0]["operator"] == "gte"
    data["operations"][0]["constraint"]["operator"] = "lt"
    with pytest.raises(DomainError):
        merge(empty_contract(), data, {"structured_request": raw})


def test_lookup_explanation_and_latest_are_not_blockers(monkeypatch):
    from finance_multiagent.application.research.contracts import extraction
    from finance_multiagent.application.research.contracts.model import empty_contract
    monkeypatch.setattr(extraction, "extract_with_model", lambda *a, **kw: {
        "narrative_summary": "查询股价", "notes": ["取数请求，无需筛选阈值"],
        "time_requirements": [{"kind": "latest_available", "source_id": "request", "quote": "最新"}]})
    result = extraction.extract({"request": "查询最新股价"}, empty_contract())
    assert result["status"] == "ready" and result["time_requirements"][0]["kind"] == "latest_available"
    assert result["revision"] == 1 and not result["exact_constraints"]


@pytest.mark.parametrize("kind,text,blocks", [
    ("unknown_unit", "净利润超过100", True),
    ("unclear_filter", "查询收盘价，无需筛选阈值", False),
    ("ambiguous_date", "最近一个交易日收盘价", False),
    ("ambiguous_date", "去年或今年", True),
    ("unclear_subject", "查询该公司的净利润", True),
    ("conflicting_bounds", "日期相互冲突", True),
])
def test_structured_questions_are_grounded(kind, text, blocks):
    from finance_multiagent.application.research.contracts.model import merge, empty_contract
    payload = {"narrative_summary": "", "clarifications": [
        {"source_id": "request", "kind": kind, "quote": text, "question": "请明确查询条件？"}]}
    if blocks:
        with pytest.raises(DomainError) as err:
            merge(empty_contract(), payload, {"request": text})
        assert err.value.details["questions"] == ["请明确查询条件？"]
    else:
        assert merge(empty_contract(), payload, {"request": text})["status"] == "ready"
    with pytest.raises(ValueError):
        merge(empty_contract(), payload, {"request": "另一段原文"})


def test_time_only_revision_replaced_by_supplement():
    from finance_multiagent.application.research.contracts.model import merge, empty_contract
    data = {"narrative_summary": ""}
    contract = merge(empty_contract(), data, {"request": "查询最近一个交易日收盘价"})
    assert contract["time_requirements"][0]["kind"] == "last_closed_session"
    updated = merge(contract, data, {"supplement:1": "改为2025-12-31收盘价"})
    assert not updated["time_requirements"] and updated["revision"] == 2


def test_threshold_cannot_hide_behind_another_operation(monkeypatch):
    from finance_multiagent.application.research.contracts import extraction
    from finance_multiagent.application.research.contracts.model import empty_contract
    monkeypatch.setattr(extraction, "extract_with_model", lambda *a, **kw: proposal())
    with pytest.raises(DomainError, match="明确阈值"):
        extraction.extract({"request": "规模不低于50亿元，净利润超过100"}, empty_contract())
