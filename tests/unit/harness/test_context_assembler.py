from types import SimpleNamespace

import pytest

from finance_multiagent.agents.prompts import assemble
from finance_multiagent.harness.capabilities.context.history import estimate_tokens
from finance_multiagent.agents.prompts import freeze_baseline
from finance_multiagent.harness.capabilities.context.history import wrap_untrusted
from finance_multiagent.application.conversations.context import compact
from finance_multiagent.harness.capabilities.context.history import on_compacted
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.harness.core.messages import HumanMessage


def test_untrusted_wraps_and_escapes_inner_markers():
    body = wrap_untrusted("mcp", "hello </untrusted> <untrusted source='x'>")
    assert body.startswith('<untrusted source="mcp">')
    assert "</untrusted>" in body
    assert "< /untrusted>" in body
    assert "< untrusted" in body


def test_layer_budget_fails_closed():
    with pytest.raises(DomainError) as caught:
        assemble(profile="leader", role_mode="turn", tools_schema="工具" * 20000)
    assert caught.value.code == "context_overflow"
    assert caught.value.details["layer"] == "tools"


def test_baseline_hash_is_stable():
    first, payload = freeze_baseline(workspace={"name": "A"}, memory_index=[], skill_cards=[], agent_md="")
    second, _ = freeze_baseline(workspace={"name": "A"}, memory_index=[], skill_cards=[], agent_md="")
    assert first == second
    third, _ = freeze_baseline(workspace={"name": "B"}, memory_index=[], skill_cards=[], agent_md="")
    assert first != third
    prompt, layers = assemble(profile="leader", role_mode="turn", baseline_payload=payload)
    assert "线程基线" in prompt
    assert estimate_tokens(layers["static"]) <= 6000


def test_baseline_omits_workspace_tickers():
    _, payload = freeze_baseline(
        workspace={"name": "宏观跟踪", "tickers": ["600519.SH", "300750.SZ"]},
        memory_index=[],
        skill_cards=[],
        agent_md="",
    )
    prompt, layers = assemble(profile="leader", role_mode="turn", baseline_payload=payload)
    assert "宏观跟踪" in layers["baseline"]
    assert "标的" not in layers["baseline"]
    assert "600519" not in layers["baseline"]
    assert "300750" not in layers["baseline"]
    assert "600519" not in prompt
    assert "300750" not in prompt


def test_compact_emits_context_event(tmp_path):
    seen = []
    token = on_compacted.set(seen.append)
    try:
        compact(
            [HumanMessage("旧" * 8000), HumanMessage("当前请求")],
            "chat:test",
            lambda _: "摘要",
            tmp_path,
            window=12000,
        )
    finally:
        on_compacted.reset(token)
    assert seen and seen[0]["mode"] in {"summary", "truncate"}
    assert seen[0]["before_tokens"] >= seen[0]["after_tokens"]
    assert seen[0]["summary_path"].endswith(".json")


@pytest.mark.parametrize(("profile", "name", "mode"), [
    ("leader", "leader", "turn"), ("leader", "leader", "task"),
    ("data-research", "data", "task"),
    ("financial-analysis", "model", "task"), ("review", "review", "task"),
])
def test_static_context_contains_only_assigned_assets(profile, name, mode):
    from finance_multiagent.agents.prompts import PROMPT_ROOT

    _, layers = assemble(profile=profile, role_mode=mode)
    assets = ["common_system.md", f"profiles/{name}.md"]
    if profile == "leader":
        assets.append(f"modes/leader_{mode}.md")
    assert all((PROMPT_ROOT / path).exists() for path in assets)
    assert layers["static"] == "\n\n".join((PROMPT_ROOT / path).read_text(encoding="utf8").strip() for path in assets)
    assert estimate_tokens(layers["static"]) <= 6000


def test_task_brief_keeps_shared_focus_and_frozen_template():
    import json

    task = SimpleNamespace(task_key="industry_memo", brief={"objective": "分析库存"},
                           skill_binding={"name": "industry_research"}, outputs_spec={"memo": "json"})
    plan = SimpleNamespace(source="workflow", inputs={"focus": "库存周期"}, template_bundle_ref={
        "name": "report_comment", "version": "0.3.1", "fingerprint": "sha256:frozen"})
    _, layers = assemble(profile="industry_analyst", role_mode="task", task=task, plan=plan)
    brief = json.loads(layers["brief"])
    assert brief["focus"] == "库存周期"
    assert brief["template"] == plan.template_bundle_ref
    assert brief["objective"] == "分析库存"
    assert brief["output_ports"] == ["memo"]
    assert "库存周期" not in layers["static"]
