"""Apply supplemental_task_suggestions after a Task succeeds."""

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.research import plans


def apply(session, plan, task, suggestions):
    items = _normalize(suggestions)
    if not items:
        return
    plans.event(
        session,
        plan,
        "skill.supplement_requested",
        {
            "task_id": encode_id("tk", task.id),
            "suggestions": items,
        },
    )
    if plan.source == "direct":
        return
    if plan.source == "workflow":
        snapshot = plan.template_snapshot or {}
        allowed = set(snapshot.get("optional_task_ids") or [])
        activated = list(plan.activated_optional_task_keys or [])
        keys = []
        for item in items:
            key = item.get("task_key") or item.get("bundle")
            if key in allowed and key not in activated and key not in keys:
                keys.append(key)
        if keys:
            try:
                plans.append_research(session, plan, {"tasks": [{"task_key": key} for key in keys]})
            except DomainError:
                return
        return
    if plan.source == "delegated":
        specs = []
        for item in items:
            key = item.get("task_key") or item.get("bundle")
            if not key:
                continue
            require(item.get("profile"), "invalid_argument", "补充研究必须显式指定角色画像")
            specs.append(
                {
                    "task_key": key,
                    "kind": "agent",
                    "profile": item["profile"],
                    "skill": item.get("bundle"),
                    "brief": {
                        "objective": item.get("reason") or "",
                        "research_scope": item.get("inputs_hint") or {},
                    },
                    "pinned_references": item.get("pinned_references") or [],
                    "outputs_spec": {"memo": "artifact"},
                }
            )
        if not specs:
            return
        try:
            plans.append_research(session, plan, {"tasks": specs[:3]})
        except DomainError:
            return


def _normalize(raw):
    if not isinstance(raw, list):
        return []
    rows = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        bundle = item.get("bundle") or item.get("task_key")
        if not bundle:
            continue
        rows.append(
            {
                "kind": item.get("kind") or "agent",
                "bundle": bundle,
                "task_key": item.get("task_key") or bundle,
                "profile": item.get("profile"),
                "pinned_references": item.get("pinned_references"),
                "reason": item.get("reason") or "",
                "inputs_hint": item.get("inputs_hint"),
            }
        )
    return rows[:3]
