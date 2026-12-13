from types import SimpleNamespace as Row
from uuid import uuid4

import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.research import direct_plan
from finance_multiagent.application.research import plans
from finance_multiagent.application.research import execution as task_runtime


def parameters(operation="percent_change", values=None):
    return {"direct_mode": "pure_calculation",
            "calculation": {"operation": operation, "values": values if values is not None else ["100", "125"]}}


def test_pure_mode_is_explicit_and_compute_only():
    _, task = direct_plan.build_direct_plan(rationale="用户给出两期数值", inputs=parameters())
    assert task["tool_grant"]["capabilities"] == ["compute"]
    assert task["brief"]["direct_mode"] == "pure_calculation"
    assert task["outputs_spec"] == {"summary": "text", "calculation_receipt": "artifact"}


@pytest.mark.parametrize("source,inputs", [
    ("delegated", parameters()), ("direct", {"calculation": {"operation": "add", "values": ["1", "2"]}}),
    ("direct", {"direct_mode": "typo"}), ("direct", parameters("percent_change", ["0", "125"])),
    ("direct", parameters("divide", ["1", "0"])), ("direct", parameters("eval")),
    ("direct", parameters("add", ["NaN", "1"])), ("direct", parameters("add", ["1e999999", "1"])),
    ("direct", {**parameters(), "calculation_receipt": {"result": "25"}}),
])
def test_invalid_calculation_never_falls_back_to_research(source, inputs):
    with pytest.raises(DomainError):
        plans.validate_inputs(source, inputs)


def test_pure_calculation_emits_replayable_receipt_and_does_not_call_an_llm(monkeypatch):
    from finance_multiagent.application.finance import calculation as calc
    spec = parameters()
    inputs = calc.freeze_inputs(spec, actor="us_test")
    plan = Row(id=uuid4(), workspace_id=uuid4(), inputs=inputs, source="direct")
    _, fields = direct_plan.build_direct_plan(rationale="演算", inputs=inputs)
    task = Row(id=uuid4(), **fields)
    run = Row(id=uuid4(), input_fingerprint="sha256:inputs", resolved_inputs={"ports": {}},
              tool_surface_hash=task_runtime.tool_hash(task, [], "direct"))
    monkeypatch.setattr(task_runtime, "surface", lambda *_: [])
    def sandbox(*args):
        return {"exit_code": 0, "stdout": "25", "stderr": "", "truncated": False}
    monkeypatch.setattr(task_runtime, "sandbox", sandbox)
    outputs, *_ = task_runtime.execute(None, plan, task, run, lambda: False, lambda *_: None)
    receipt = outputs["calculation_receipt"]
    assert receipt["operation"] == "percent_change" and receipt["values"] == ["100", "125"]
    assert receipt["result"] == "25" and receipt["unit"] == "%"
    assert receipt["source"]["actor"] == "us_test"
    assert receipt["task_run_id"] == "tr_" + run.id.hex
    assert receipt["input_fingerprint"] == run.input_fingerprint
    assert "25%" in outputs["summary"]
    monkeypatch.setattr(task_runtime, "sandbox", lambda *a: {"exit_code": 0, "stdout": "42"})
    with pytest.raises(DomainError):
        task_runtime.execute(None, plan, task, run, lambda: False, lambda *_: None)


def test_chat_calculator_binds_original_literals_and_normalizes_units():
    from finance_multiagent.application.finance import calculation as calc
    message = "收入从 1,000万元 增至 0.125亿元，增长率是多少？"
    turn = Row(id=uuid4(), input_json={"content": message})
    frozen = calc.freeze_inputs(parameters(values=["1,000万元", "0.125亿元"]), actor="us_demo", turn=turn)
    assert frozen["calculation"]["values"] == ["10000000", "12500000"]
    source = frozen["calculation_source"]
    assert source["turn_id"] == "tu_" + turn.id.hex and source["kind"] == "user_message"
    assert [message[x["start"]:x["end"]] for x in source["operands"]] == ["1,000万元", "0.125亿元"]


@pytest.mark.parametrize("question,values", [
    ("收入从 100 增至 125，增长率是多少？", ["100", "126"]),
    ("从 -100元 到 125元", ["100元", "125元"]),
    ("从 10% 到 12%", ["10", "12"]),
    ("100美元和125元求和", ["100美元", "125元"]),
    ("查询 2024 和 2025 年营业收入", ["2024", "2025"]),
    ("查询 600519.SH 在 2025 年的收入", ["600519", "2025"]),
    ("1125 与 100", ["125", "100"]),
    ("1 million 和 2 billion 的增幅是多少", ["1", "2"]),
    ("10 USD 与 20 EUR 相加", ["10", "20"]),
    ("100英镑加125元", ["100", "125"]),
    ("1 与 －2 相加", ["1", "2"]),
    ("分别为 1 -2，求和", ["1", "2"]),
    ("10公顷和20亩求和", ["10", "20"]),
    ("2e3 和 4 求和", ["3", "4"]),
])
def test_chat_rejects_unbound_operands(question, values):
    from finance_multiagent.application.finance import calculation as calc
    with pytest.raises(DomainError):
        calc.freeze_inputs(parameters("add", values), actor="us_demo",
                           turn=Row(id=uuid4(), input_json={"content":question}))


@pytest.mark.parametrize("message,operation,values,result,unit", [
    ("收入从 100 增到 125，增长率是多少？", "percent_change", ["100", "125"], "25", "%"),
    ("100万元乘以 5% 是多少？", "multiply", ["100万元", "5%"], "50000", "元"),
    ("计算 负2.5 和 1.5 的和", "add", ["负2.5", "1.5"], "-1", ""),
    ("求 10 USD 和 2美元 的和", "add", ["10 USD", "2美元"], "12", "美元"),
])
def test_natural_language_arithmetic_preserves_units(message, operation, values, result, unit):
    from finance_multiagent.application.finance import calculation as calc

    frozen = calc.freeze_inputs(parameters(operation, values), actor="us_demo",
                                turn=Row(id=uuid4(), input_json={"content":message}))
    assert calc.validate_spec(frozen["calculation"]) == result
    assert frozen["calculation_source"]["result_unit"] == unit


def test_create_pure_plan_freezes_authenticated_source_and_declares_durable_port(monkeypatch):
    from unittest.mock import Mock
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence import execution_budget
    user, ws = Row(id=uuid4()), Row(id=uuid4(), owner_id=uuid4(), status="active", turn_limit_cny=20)
    monkeypatch.setattr(execution_budget, 'configure', lambda *_: None)
    monkeypatch.setattr(plans, "current_user", lambda _: user)
    monkeypatch.setattr(plans, "owned_workspace", lambda *_: ws)
    monkeypatch.setattr(plans, "event", lambda *_: None)
    session = Mock()
    created_tasks = []
    session.add_all.side_effect = lambda rows: created_tasks.extend(rows)
    body = {"source": "direct", "mode_rationale": "用户纯计算", "workspace_id": "ws_test", "inputs": parameters()}
    plan = plans.create(session, body)
    assert isinstance(plan, Plan) and created_tasks == []
    assert plan.inputs["calculation_source"]["actor"] == "us_" + user.id.hex
    assert plan.root_spec['outputs_spec']['calculation_receipt'] == 'artifact'
    with pytest.raises(DomainError):
        plans.create(session, {**body, "inputs": {**parameters(), "calculation_source": {"actor": "fake"}}})


def test_direct_ack_cannot_report_pure_success_without_committed_artifact(monkeypatch):
    import json
    from contextlib import nullcontext
    from unittest.mock import Mock
    from finance_multiagent.application.research import tools as research

    db = Mock()
    plan = Row(status="succeeded", inputs=parameters())
    task = Row(current_task_run_id=uuid4(), last_error=None)
    run = Row(status="succeeded", output_ports={"summary":"25%"}, error=None)
    db.get.side_effect = [plan, run]
    monkeypatch.setattr(research, "session_factory", lambda: lambda: nullcontext(db))
    monkeypatch.setattr(plans, "task_rows", lambda *_: [task])
    ack = json.loads(research._direct_result("pl_" + uuid4().hex, lambda: False))
    assert ack["ok"] is False and ack["summary"] is None


def test_forged_chat_turn_in_another_workspace_cannot_authorize_inputs(monkeypatch):
    from unittest.mock import Mock
    user, ws = Row(id=uuid4()), Row(id=uuid4(), status="active")
    monkeypatch.setattr(plans, "current_user", lambda _: user)
    monkeypatch.setattr(plans, "owned_workspace", lambda *_: ws)
    db = Mock()
    thread = Row(id=uuid4(), workspace_id=ws.id)
    turn = Row(id=uuid4(), thread_id=thread.id, workspace_id=uuid4(),
               input_json={"content": "从 100 增到 125，增长率是多少？"})
    db.get.side_effect = [thread, turn]
    with pytest.raises(DomainError):
        plans.create(db, {"workspace_id": "ws_" + ws.id.hex, "origin_thread_id": "th_" + thread.id.hex,
                          "inputs": parameters(), "source":"direct", "mode_rationale":"演算"}, turn_id=turn.id)
    db.add.assert_not_called()


def test_leader_calculator_creates_a_compute_only_plan(monkeypatch):
    import json
    from contextlib import nullcontext
    from unittest.mock import Mock
    from finance_multiagent.application.research import tools as research
    from finance_multiagent.application.conversations.runner import turn_tools
    from finance_multiagent.application.workspaces import tool_execution
    monkeypatch.setattr(tool_execution, "recover_workspace", lambda context: None)

    turn = Row(id=uuid4(), workspace_id=uuid4(), thread_id=uuid4(),
               input_json={"content":"收入从 100 增到 125，增长率是多少？", "attachments":[{"id":"unused"}]},
               skill_binding={"name":"selected", "fingerprint":"hash"})
    db = Mock()
    monkeypatch.setattr(research, "session_factory", lambda:lambda:nullcontext(db))
    monkeypatch.setattr(research, "find_receipt", lambda *a, **kw: None)
    monkeypatch.setattr(research, "save_receipt", lambda *a, **kw: None)
    create = Mock(return_value=Row(id=uuid4(), status="planned"))
    monkeypatch.setattr(plans, "create", create)
    ref = {"artifact_id":"art_example", "version":1, "content_hash":"sha256:result"}
    monkeypatch.setattr(research, "_direct_result", lambda *_: json.dumps({"ok":True,"calculation_receipt":ref}))
    tool, = [entry for entry in turn_tools(turn, uuid4(), lambda: False, []) if entry.name == "calculator"]
    assert tool.name == "calculator" and json.loads(tool.invoke(parameters()["calculation"]))["calculation_receipt"] == ref
    body = create.call_args.args[1]
    assert body["inputs"] == parameters() and body["skill_refs"] == []
    assert create.call_args.kwargs["turn_id"] == turn.id
    plan_tool = research.make_plan_tool(turn, lambda:False)
    assert not json.loads(plan_tool.invoke({"inputs":parameters()}))["ok"]
    create.assert_called_once()


def test_chat_only_links_complete_calculation_receipts():
    from unittest.mock import Mock
    from finance_multiagent.application.conversations import runner

    db = Mock()
    ref = {"artifact_id":"art_ok", "version":1, "content_hash":"sha256:example"}
    db.scalars.return_value = [None, {"calculation_receipt":{"artifact_id":"art_partial"}},
                               {"calculation_receipt":ref}]
    assert runner._calculation_receipts(db, Row(id=uuid4(), thread_id=uuid4(), workspace_id=uuid4())) == [ref]


def test_chat_history_exposes_receipt_separately_from_market_citations():
    from finance_multiagent.application.conversations.service import _assistant_message
    ref = {"artifact_id":"art_fixture", "version":1, "content_hash":"sha256:digest"}
    turn = Row(id=uuid4(),thread_id=uuid4(),status="succeeded",
               answer_json={"content":"25%", "calculation_receipt":ref})
    message = _assistant_message(turn, "today", None)
    assert message.get("calculation_receipt") == ref and message["citations"] == []
