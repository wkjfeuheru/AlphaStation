from uuid import uuid4

from finance_multiagent.harness.capabilities.telemetry.service import args_hash
from finance_multiagent.harness.capabilities.telemetry.service import call_fields
from finance_multiagent.harness.capabilities.telemetry.service import estimate_tokens
from finance_multiagent.harness.capabilities.telemetry.service import eviction_policy
from finance_multiagent.harness.capabilities.telemetry.service import resolve_id
from finance_multiagent.harness.capabilities.telemetry.service import result_fields
from finance_multiagent.harness.runtime.invocations import tool_call_id
from finance_multiagent.shared.ids import encode_id


def test_args_hash_is_stable_and_sensitive_to_payload():
    assert args_hash({"q": "茅台"}) == args_hash({"q": "茅台"})
    assert args_hash({"q": "茅台"}) != args_hash({"q": "五粮液"})


def test_resolve_id_prefers_provider_id_then_falls_back_to_stable_hash():
    token = tool_call_id.set("provider-id")
    try:
        assert resolve_id(tool="plan.create", args={"x": 1}, turn_id=uuid4()) == "provider-id"
    finally:
        tool_call_id.reset(token)
    turn = uuid4()
    first = resolve_id(tool="plan.create", args={"x": 1}, turn_id=turn)
    assert first.startswith("tc_")
    assert first == resolve_id(tool="plan.create", args={"x": 1}, turn_id=turn)
    assert first != resolve_id(tool="plan.create", args={"x": 2}, turn_id=turn)


def test_call_and_result_events_include_required_fields():
    turn, run = uuid4(), uuid4()
    token = tool_call_id.set("call-1")
    try:
        called = call_fields(tool="fuyao::quote", agent="task", args={"code": "600519"}, turn_id=turn, task_run_id=run)
        failed = result_fields(
            tool="fuyao::quote",
            agent="task",
            status="error",
            args={"code": "600519"},
            turn_id=turn,
            task_run_id=run,
            duration_ms=12,
            result_summary="上游失败",
            provenance_ids=["prv_abc"],
        )
    finally:
        tool_call_id.reset(token)
    assert called["tool_call_id"] == failed["tool_call_id"] == "call-1"
    assert called["args_hash"] == failed["args_hash"] == args_hash({"code": "600519"})
    assert called["turn_id"] == encode_id("tu", turn)
    assert called["task_run_id"] == encode_id("tr", run)
    assert failed["provenance_ids"] == ["prv_abc"]
    assert failed["status"] == "error"


def test_file_and_provenance_tools_never_evict():
    assert eviction_policy("workspace-files::files.read") == "never"
    assert eviction_policy("provenance_read") == "never"
    assert eviction_policy("fuyao::get_a_share_prices_snapshot") == "truncate"


def test_token_estimate_uses_character_budget():
    assert estimate_tokens("abcd") == 3
    assert estimate_tokens("") == 0
