"""Layered context assembly, untrusted wrapping, and baseline freeze."""

import hashlib
import json
from finance_multiagent.harness.capabilities.context.history import estimate_tokens, wrap_untrusted
from pathlib import Path

from finance_multiagent.shared.errors import DomainError

PROMPT_ROOT = Path(__file__).resolve().parent / "resources" / "prompts"
PROFILE_FILE = {
    "leader": "profiles/leader.md",
    "data-research": "profiles/data.md",
    "industry_analyst": "subagents/industry_analyst.md",
    "financial_analyst": "subagents/financial_analyst.md",
    "financial-analysis": "profiles/model.md",
    "review": "profiles/review.md",
}
BUDGETS = {
    "tools": 10000,
    "static": 6000,
    "baseline": 8000,
    "brief": 2000,
    "reserve": 4000,
}






def freeze_baseline(*, workspace=None, memory_index=None, skill_cards=None, agent_md=""):
    workspace = {key: value for key, value in dict(workspace or {}).items() if key != "tickers"}
    payload = {
        "workspace": workspace,
        "memory_index": memory_index or [],
        "skill_cards": skill_cards or [],
        "agent_md": agent_md or "",
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest(), payload


def render_baseline(payload):
    lines = ["线程基线："]
    workspace = payload.get("workspace") or {}
    name = str(workspace.get("name") or "").strip()
    if name:
        lines.append(f"工作区 {name}")
    for card in payload.get("skill_cards") or []:
        lines.append(f"技能 {card.get('name')} {card.get('version') or ''}".strip())
    for item in payload.get("memory_index") or []:
        lines.append(f"记忆 {item.get('scope')} v{item.get('version')} {item.get('preview') or ''}".strip())
    if payload.get("agent_md"):
        lines.append(payload["agent_md"][:4000])
    return "\n".join(lines)


def render_brief(task, plan=None):
    if task is None:
        return ""
    binding = task.skill_binding or {}
    brief = task.brief or {}
    template = plan.template_bundle_ref if plan and plan.source == "workflow" else None
    return json.dumps(
        {
            "focus": (plan.inputs or {}).get("focus") if plan else None,
            "template": {k: template[k] for k in ("name", "version", "fingerprint") if k in template} if template else None,
            "output_ports": list(task.outputs_spec or {}),
            "task_key": task.task_key,
            "objective": brief.get("objective"),
            "bundle_id": binding.get("name"),
            "required_capabilities": binding.get("required_capabilities") or [],
            "pinned_references": binding.get("pinned_references") or [],
            "reference_budget": binding.get("reference_budget", 3),
            "research_scope": brief.get("research_scope"),
            "execution_budget": brief.get("execution_budget"),
            "plan_source": None if plan is None else plan.source,
        },
        ensure_ascii=False,
    )


def static_system(profile, role_mode):
    if profile not in PROFILE_FILE or role_mode not in ({"turn", "task"} if profile == "leader" else {"task"}):
        raise DomainError("invalid_argument", "未知的研究画像或运行模式")
    assets = ["common_system.md", PROFILE_FILE[profile]]
    if profile == "leader":
        assets.append(f"modes/leader_{role_mode}.md")
    return "\n\n".join(_read(name) for name in assets)


def assemble(
    *,
    profile,
    role_mode,
    tools_schema="",
    baseline_payload=None,
    task=None,
    plan=None,
    user_text="",
    untrusted=(),
    deltas=(),
):
    layers = {
        "tools": tools_schema or "",
        "static": static_system(profile, role_mode),
        "baseline": render_baseline(baseline_payload or {}),
        "brief": render_brief(task, plan) if role_mode == "task" else "",
    }
    _check("tools", layers["tools"], BUDGETS["tools"], fail="context_overflow")
    _check("static", layers["static"], BUDGETS["static"], fail="context_overflow")
    _check("baseline", layers["baseline"], BUDGETS["baseline"], fail="context_overflow")
    if layers["brief"]:
        _check("brief", layers["brief"], BUDGETS["brief"], fail="context_overflow")
    blocks = [layers["static"], layers["baseline"]]
    if layers["brief"]:
        blocks.append("Task Brief:\n" + layers["brief"])
    for delta in deltas:
        blocks.append("baseline_delta:\n" + str(delta))
    for source, payload in untrusted:
        blocks.append(wrap_untrusted(source, payload))
    if user_text:
        blocks.append(user_text)
    prompt = "\n\n".join(item for item in blocks if item)
    return prompt, layers


def _check(name, text, budget, fail):
    used = estimate_tokens(text)
    if used > budget:
        raise DomainError(fail, f"{name} 层超出 {budget} tokens", {"layer": name, "tokens": used})


def _read(name):
    return (PROMPT_ROOT / name).read_text(encoding="utf-8").strip()


def system_prompt(mode):
    from finance_multiagent.agents.prompts import static_system

    if mode == "turn":
        return static_system("leader", "turn")
    if mode == "direct":
        return static_system("leader", "task")
    return (PROMPT_ROOT / "common_system.md").read_text(encoding="utf-8").strip()

