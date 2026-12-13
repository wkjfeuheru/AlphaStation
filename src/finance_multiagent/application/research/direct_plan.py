from finance_multiagent.shared.errors import DomainError

LEADER_DIRECT_CAPABILITIES = ["data.disclosure", "data.financial", "data.market", "data.industry", "data.macro", "data.news", "files", "compute", "skill"]


def build_direct_plan(*, rationale, inputs, tasks=None, template=None, source="direct", completion_policy=None):
    if source != "direct":
        raise DomainError("not_implemented", "此入口仅构造 Direct 根执行规格")
    if tasks or template or (completion_policy or {}).get("mode") == "acceptance":
        raise DomainError("direct_task_invalid", "Direct 使用主 Agent 根执行，不接收固定模板、任务图或图验收策略")
    if not rationale or not str(rationale).strip():
        raise DomainError("invalid_argument", "mode_rationale 必填")
    if not isinstance(inputs, dict) or not inputs:
        raise DomainError("invalid_argument", "inputs 必填")
    plan = {
        "source": "direct",
        "mode_rationale": str(rationale).strip(),
        "template_name": None,
        "inputs": inputs,
        "completion_policy": {"mode": "all_tasks"},
        "status": "running",
    }
    task = {
        "task_key": "research",
        "kind": "agent",
        "profile": "leader",
        "brief": {
            "objective": inputs.get("question") or inputs.get("objective") or "",
            "research_scope": {key: inputs.get(key) for key in ("ticker", "as_of") if inputs.get(key)},
        },
        "tool_grant": {"capabilities": list(LEADER_DIRECT_CAPABILITIES), "deny": []},
        "skill_binding": None,
    }
    task["outputs_spec"] = {"summary": "text"}
    if inputs.get("direct_mode") == "pure_calculation":
        task["tool_grant"] = {"capabilities": ["compute"], "deny": []}
        task["brief"]["direct_mode"] = "pure_calculation"
        task["outputs_spec"]["calculation_receipt"] = "artifact"
    return plan, task
