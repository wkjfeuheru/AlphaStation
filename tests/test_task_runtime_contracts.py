from types import SimpleNamespace

from finance_multiagent.execution.calc import modeling
from finance_multiagent.delivery.reports import report_workflow
from finance_multiagent.runtime.tasks import task_runtime


def test_valuation_observed_falls_back_when_analysis_not_mapping():
    fact = {"fact_id": "price"}
    assert task_runtime.valuation_observed({"facts": [fact]}) == [fact]
    assert task_runtime.valuation_observed({"analysis": "text", "facts": [fact]}) == [fact]
    assert task_runtime.valuation_observed({"analysis": {"source_facts": [fact]}}) == [fact]
    assert task_runtime.valuation_observed({}) == []


def test_finalize_ports_includes_valuation_facts_before_snapshot(monkeypatch):
    task = SimpleNamespace(task_key="valuation", outputs_spec={"facts": "json"})
    plan = SimpleNamespace(inputs={"ticker": "600519.SH", "dcf": {"wacc": "0.1"}})
    seen = {}

    def compose(facts, inputs=None, bundle=None, sandbox_results=None):
        seen["facts"], seen["inputs"] = facts, inputs
        return [{"fact_id": "dcf_per_share", "metric": "dcf_per_share"}], {
            "fact_ids": ["dcf_per_share"], "method": "dcf",
        }

    monkeypatch.setattr(task_runtime, "builtin_allowed", lambda *_: True)
    monkeypatch.setattr(modeling, "compose_valuation", compose)
    upstream = {"facts": [{"fact_id": "price", "metric": "last_price"}]}
    ports = task_runtime.finalize_ports(
        plan, task, {}, upstream,
        {"price": {"fact_id": "price", "metric": "last_price"}}, {}, None, [],
    )
    assert seen["facts"] == upstream["facts"]
    assert seen["inputs"] == plan.inputs
    assert [item["fact_id"] for item in ports["facts"]] == ["price", "dcf_per_share"]
    assert set(ports["model_artifact"]["fact_ids"]) <= {item["fact_id"] for item in ports["facts"]}


def test_fin_analyze_wraps_analysis_with_source_facts():
    task = SimpleNamespace(task_key="fin_analyze", outputs_spec={})
    upstream = {"facts": [{"fact_id": "price"}]}
    ports = task_runtime.finalize_ports(
        SimpleNamespace(inputs={}), task, {"analysis": {"summary": "ok"}},
        upstream, {}, {}, None, [],
    )
    assert ports["analysis"] == {"summary": {"summary": "ok"}, "source_facts": upstream["facts"]}


def test_fact_ids_merges_all_submitted_fact_refs(monkeypatch):
    values = {
        "facts_a": [{"fact_id": "a"}],
        "facts_b": [{"fact_id": "b"}, {"fact_id": "a"}],
    }
    monkeypatch.setattr(report_workflow, "value", lambda _s, _pid, ref: values[ref])
    assert report_workflow.fact_ids(None, None, ["facts_a", "facts_b"]) == {"a", "b"}
def test_denied_valuation_cannot_publish_derived_facts():
    task = SimpleNamespace(task_key="valuation", profile="financial-analysis",
                           tool_grant={"capabilities": []}, outputs_spec={"facts": "json"})
    price = dict(fact_id="price", metric="last_price", value="12", unit="元", as_of="2026-05-05",
                 ticker="600519.SH", currency="CNY", request_id="req_a")
    eps = {**price, "fact_id": "eps", "metric": "basic_eps", "value": "3", "unit": "元/股", "period": "FY"}
    ports = task_runtime.finalize_ports(SimpleNamespace(inputs={}), task, {}, {"facts": [price, eps]},
                                        {}, {}, None, [])
    assert ports["facts"] == []
    assert ports["model_artifact"]["fact_ids"] == []


def test_compute_grant_is_reflected_in_frozen_tool_surface():
    from finance_multiagent.runtime.tasks.task_graph import digest

    for profile, source in [("leader", "direct"), ("domain-research", "delegated"),
                            ("financial-analysis", "workflow")]:
        task = SimpleNamespace(profile=profile, task_key="research", skill_binding=None,
                               tool_grant={"capabilities": ["compute"]})
        assert task_runtime.tool_hash(task, [], source) == digest({"builtins": ["py.exec"], "mcp": []})
        task.tool_grant["deny"] = ["py.exec"]
        assert task_runtime.tool_hash(task, [], source) == digest({"builtins": [], "mcp": []})
    task.profile, task.tool_grant = "leader", {"capabilities": ["compute"]}
    assert task_runtime.tool_hash(task, [], "delegated") == digest({"builtins": [], "mcp": []})

def test_workflow_focus_is_one_plan_level_research_question():
    import pytest
    from finance_multiagent.core.domain import DomainError
    from finance_multiagent.runtime.planning.plans import validate_inputs

    inputs = {"ticker": "DEMO", "as_of": "2026-11-29"}
    validate_inputs("workflow", {**inputs, "focus": "关注库存"})
    with pytest.raises(DomainError):
        validate_inputs("workflow", {**inputs, "focus": {"review": "approve"}})

def test_direct_and_domain_calculation_tool_returns_a_recorded_reference(monkeypatch):
    import json
    from unittest.mock import Mock
    from uuid import uuid4

    def run_in_sandbox(*args, **kwargs):
        code = args[4]
        if code == "pass":
            return {"exit_code": 0, "stdout": "", "stderr": ""}
        if code == "raise ValueError()":
            return {"exit_code": 1, "stdout": "", "stderr": "ValueError"}
        return {"exit_code": 0, "stdout": "105", "stderr": ""}

    monkeypatch.setattr(task_runtime, "sandbox", run_in_sandbox)
    monkeypatch.setattr(task_runtime, "surface", lambda *_: [])
    monkeypatch.setattr(modeling, "fetch_result_json", lambda *_: None)
    for profile, source in [("leader", "direct"), ("domain-research", "delegated")]:
        plan = SimpleNamespace(source=source, id=uuid4(), workspace_id=uuid4(), evaluator_task_id=None,
                               template_name=None, inputs={"question": "计算同比"})
        task = SimpleNamespace(id=uuid4(), kind="agent", profile=profile, task_key="research",
                               skill_binding=None, outputs_spec={"summary": "text"}, brief={"objective": "计算"},
                               tool_grant={"capabilities": ["compute"]})
        run = SimpleNamespace(id=uuid4(), resolved_inputs={"ports": {}}, input_fingerprint="sha256:inputs",
                              tool_surface_hash=task_runtime.tool_hash(task, [], source))
        events = []
        def invoke(**kwargs):
            py = next(t for t in kwargs["tools"] if t.name == "py_exec")
            for code in ("pass", "raise ValueError()"):
                incomplete = json.loads(py.invoke({"code": code}))
                assert "calculation_ref" not in incomplete
            receipt = json.loads(py.invoke({"code": "print(100 + 5)"}))
            assert receipt["calculation_ref"] == events[-1][1]["calculation_ref"]
            assert events[-1][1]["input_fingerprint"] == run.input_fingerprint
            return receipt["calculation_ref"], {}, "checkpoint"

        monkeypatch.setattr(task_runtime, "run_agent", invoke)
        session = Mock()
        session.scalar.side_effect = [None, 1]
        result = task_runtime.execute(session, plan, task, run, lambda: False,
                                      lambda kind, fields: events.append((kind, fields)))
        assert result[0]["summary"].startswith("calc:")
        assert [kind for kind, _ in events] == ["tool.call", "tool.result"] * 3


def test_manual_calc_claim_cannot_use_a_raw_data_reference_as_calculation_evidence():
    from finance_multiagent.delivery import contracts
    from finance_multiagent.core.domain import DomainError
    import pytest

    doc = {"memo_type": "domain_memo", "subject": {"scope": "ticker", "code": "A", "as_of": "2026-11-20"},
           "claims": [{"id": "c", "statement": "同比增长 5% [CALC]", "topic": "company",
                       "confidence": "high", "evidence_refs": ["prv:raw"]}], "posture": "review-ready"}
    with pytest.raises(DomainError):
        contracts.validate({"kind": "composite"}, {"memo": doc}, calculation_refs=set())
    doc["claims"][0]["evidence_refs"].append("calc:run:call")
    contracts.validate({"kind": "composite"}, {"memo": doc}, calculation_refs={"calc:run:call"})
