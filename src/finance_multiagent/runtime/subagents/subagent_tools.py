"""Discover and invoke only the capabilities granted to a specific execution."""
from decimal import Decimal, InvalidOperation
from fnmatch import fnmatchcase
import json
from typing import Literal

from jsonschema import ValidationError as SchemaError, validate
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from referencing import Registry
from sqlalchemy import select

from finance_multiagent.agent.runtime import ToolCall
from finance_multiagent.agent.tool_invocations import tool_call_id
from finance_multiagent.db.execution import ToolInvocation
from finance_multiagent.db.models import ProvenanceRecord
from finance_multiagent.db.orchestration import Bundle, Skill
from finance_multiagent.db.session import session_factory
from finance_multiagent.db.subagents import SubagentDispatch, SubagentInstance
from ...core.domain import DomainError
from ...core.ids import encode_id, new_uuid
from ...governance import execution_budget as budget
from ..roots import root_execution as root
from ...services import skills
from . import subagent_roles as roles, subagents
from finance_multiagent.services.artifact_content import read_artifact
from ...core.clock import now
from ..tasks.execution_context import INVOCATION
from finance_multiagent.services.sandbox_contract import PYTHON_TOOL, PythonProgram
from ..tasks.task_graph import digest, require


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Search(Payload):
    query: str = Field(default="", max_length=300)


class Name(Payload):
    name: str = Field(min_length=1, max_length=200)


class LoadSkill(Name):
    fingerprint: str | None = None
    reference: str | None = Field(default=None, max_length=160)


class Invoke(Name):
    arguments: dict


class Read(Payload):
    ref: str = Field(min_length=1, max_length=100)
    offset: int = Field(default=0, ge=0, le=600000)


class Write(Payload):
    label: str = Field(pattern=r"^[A-Za-z0-9_-]{1,60}$")
    content: str = Field(min_length=1, max_length=12000)


class Check(Read):
    kind: Literal["exists", "numeric"]
    path: list[str | int] = Field(default_factory=list, max_length=12)
    expected: str | None = Field(default=None, max_length=100)


LOCAL_TOOLS = {
    "artifact.read": ("读取本任务冻结的附件或产物", Read),
    "evidence.read": ("读取本任务的证据", Read),
    "artifact.write": ("保存本任务的新产物或审核意见", Write),
    "review.check": ("执行引用存在性或冻结数值对照，返回确定性结果", Check),
    PYTHON_TOOL: ("使用独立 Python 沙箱计算。显式传入冻结引用和必需产物，写出 result.json 摘要", PythonProgram),
}


def compare_value(value, path, expected):
    try:
        for part in path:
            if isinstance(value, dict) and type(part) is str:
                value = value[part]
            elif isinstance(value, list) and type(part) is int and part >= 0:
                value = value[part]
            else:
                return "unverifiable"
        if type(value) not in (str, int) or not isinstance(expected, str):
            return "unverifiable"
        actual, target = Decimal(str(value)), Decimal(expected)
        if actual.is_finite() and target.is_finite():
            return "matched" if actual == target else "mismatch"
    except (KeyError, IndexError, InvalidOperation, ValueError):
        pass
    return "unverifiable"


def remote_tools(session, plan):
    from ..roots.root_runtime import spec
    from ..tasks.task_runtime import surface
    agent = spec(plan)
    agent.skill_binding = None
    grant = set(agent.tool_grant.get("capabilities", ()))
    return {view.qualified_name: (view, schema) for view, schema in surface(session, agent)
            if view.capabilities and set(view.capabilities) <= grant
            and not any(word in view.original_name.lower() for word in
                        ("delete", "write", "update", "insert", "upload", "exec"))}


def available_skills(session, plan, names, role_id, *, pins=None):
    names = [name for name in names if permitted(plan, name, capability="skill")]
    if not names:
        return {}
    rows = session.scalars(select(Skill).where(Skill.name.in_(names), Skill.status == "enabled"))
    found = {}
    for row in rows:
        if pins is not None and row.name not in pins:
            continue
        bundle = session.get(Bundle, row.current_bundle_id)
        if (bundle and bundle.status == "current" and role_id in bundle.manifest.get("allowed_profiles", [])
                and (pins is None or pins[row.name] == bundle.fingerprint)
                and all(permitted(plan, cap, capability=cap)
                        for cap in bundle.manifest["required_capabilities"])):
            found[row.name] = (row, bundle)
    return found


def permitted(plan, name, *, capability=None):
    grant = plan.root_spec["tool_grant"]
    return ((capability is None or capability in grant.get("capabilities", ()))
            and not any(fnmatchcase(name, pattern) for pattern in grant.get("deny", ())))


def tool_contract(plan, name):
    if name == PYTHON_TOOL:
        from ...services.sandbox_client import images
        image = images().get("python")
        if plan.orchestration["constraints"].get("no_code") or not image:
            return None
        return digest({"schema":PythonProgram.model_json_schema(), "image":image})
    return digest(LOCAL_TOOLS[name][1].model_json_schema())


def effective(session, plan, registration):
    role = roles.active(registration.role_id, registration.role_fingerprint)
    live = remote_tools(session, plan) if set(registration.grant["tools"]).intersection(roles.REMOTE) else {}
    names = {name for name in registration.grant["tools"] if name in (LOCAL_TOOLS.keys() | live.keys())
             and permitted(plan, name)}
    pins = available_skills(session, plan, registration.grant["skills"], role.id)
    return {"tools": {name: fingerprint for name in sorted(names)
                      if (fingerprint := digest(live[name][1]) if name in live else tool_contract(plan, name))},
            "skills": {name: bundle.fingerprint for name, (_, bundle) in pins.items()}}


def matches(query, item):
    return not query or query.casefold() in " ".join(str(x) for x in item.values()).casefold()


def skill_cards(pins, query):
    return [item for name, (row, bundle) in sorted(pins.items())
            if matches(query, item := {"name": name, "description": row.description, "version": bundle.version,
                                       "fingerprint": bundle.fingerprint})]


def skill_text(row, bundle, payload):
    require(payload.fingerprint in (None, bundle.fingerprint), "capability_unavailable", "Skill 版本已变化")
    path = "SKILL.md"
    if payload.reference is not None:
        path = next((item["path"] for item in (row.references or []) if item["name"] == payload.reference), None)
        require(path and path in bundle.manifest["files"], "not_found", "Skill 参考资料不可用")
    return {"name": row.name, "version": bundle.version, "fingerprint": bundle.fingerprint,
            "content": skills.read_file(bundle, path).decode("utf-8-sig")[:16000]}


def wrapped(name, description, schema, callback):
    def handle(raw):
        try:
            payload = schema.model_validate(raw)
            return json.dumps(callback(payload), ensure_ascii=False, default=str)
        except ValidationError:
            return json.dumps({"error": "contract_violation", "message": "工具参数不符合约定"}, ensure_ascii=False)
        except DomainError as exc:
            return json.dumps({"error": exc.code, "message": exc.message, "details": exc.details}, ensure_ascii=False)
    return ToolCall(name, description, schema.model_json_schema(), handle)


def planner_tools(owner, phase, *, mode="planning"):
    from ..ptc.ptc_runtime import approved_tools

    def control(payload):
        ident = tool_call_id.get()
        require(ident, "contract_violation", "缺少派发调用身份")
        with session_factory()() as s:
            result = subagents.dispatch(s, owner, payload.model_dump(mode="json"),
                                         request_id=f"agent:{phase}:{digest(ident)[7:]}")
            s.commit()
            return result

    def wait(payload):
        with session_factory()() as s:
            result = subagents.wait(s, owner, payload.model_dump())
            s.commit()
            return result

    def search_tools(payload):
        with session_factory()() as s:
            plan, _ = root.guard(s, owner)
            allow = approved_tools() if mode in {"ptc","hybrid"} else set()
            items = [] if mode == "ptc" else [
                {"kind": "role", **roles.card(role)} for role in roles.catalog().values() if role.enabled]
            items.extend({"kind": "tool", "name": name, "description": schema.get("description", "")[:300],
                          "ptc_available": name in allow}
                         for name, (_, schema) in remote_tools(s, plan).items() if mode != "ptc" or name in allow)
            if mode in {"ptc","hybrid"} and tool_contract(plan, PYTHON_TOOL) and permitted(plan, PYTHON_TOOL):
                items.append({"kind":"tool","name":PYTHON_TOOL,"description":LOCAL_TOOLS[PYTHON_TOOL][0],"ptc_available":True})
            return [item for item in items if matches(payload.query, item)][:30]

    def load_tool(payload):
        with session_factory()() as s:
            plan, _ = root.guard(s, owner)
            if payload.name == PYTHON_TOOL and mode in {"ptc","hybrid"} and tool_contract(plan, PYTHON_TOOL):
                require(permitted(plan, PYTHON_TOOL), "permission_denied", "Python 计算未授权")
                return {"name":payload.name,"schema":PythonProgram.model_json_schema()}
            require(mode != "ptc" or payload.name in approved_tools(), "permission_denied", "PTC 未授权该工具")
            selected = remote_tools(s, plan).get(payload.name)
            require(selected, "permission_denied", "当前未授权该工具")
            return {"name": payload.name, "schema": selected[1]["input_schema"]}

    def planner_skills(s, plan):
        names = {name for role in roles.catalog().values() if role.enabled for name in role.skills}
        return available_skills(s, plan, names, "leader")

    def search_skills(payload):
        with session_factory()() as s:
            plan, _ = root.guard(s, owner)
            return skill_cards(planner_skills(s, plan), payload.query)

    def load_skill(payload):
        with session_factory()() as s:
            plan, _ = root.guard(s, owner)
            selected = planner_skills(s, plan).get(payload.name)
            require(selected, "permission_denied", "当前未授权该 Skill")
            return skill_text(*selected, payload)

    dispatch_tools = [
        wrapped("agent_dispatch", "登记子任务。相同调用只创建一次；使用当前计划版本", subagents.Dispatch, control),
        wrapped("agent_wait", "按依赖等待既有子任务，独立工作可继续", subagents.Wait, wait),
    ] if mode in {"planning","hybrid"} else []
    return [*dispatch_tools,
        wrapped("tool_search", "搜索可用角色及工具简介", Search, search_tools),
        wrapped("tool_load", "加载授权工具的参数 Schema", Name, load_tool),
        wrapped("skill_search", "搜索授权 Skill 简介", Search, search_skills),
        wrapped("skill_load", "加载指定版本的 Skill 正文或参考资料", LoadSkill, load_skill),
    ]


def task_scope(session, owner):
    from ..roots.branch_runtime import guard
    plan, task, run = guard(session, owner)
    instance = session.scalar(select(SubagentInstance).where(SubagentInstance.task_run_id == run.id)
                              .execution_options(populate_existing=True))
    require(instance and instance.depth == 1 and plan.execution_mode in {"planning", "hybrid"},
            "permission_denied", "子任务执行身份无效")
    dispatch = session.get(SubagentDispatch, instance.dispatch_id)
    role = roles.active(dispatch.role_id, dispatch.role_fingerprint)
    return plan, task, run, instance, dispatch, role


def live_tools(session, plan, instance):
    captured = instance.effective_grant["tools"]
    remote = remote_tools(session, plan) if set(captured).intersection(roles.REMOTE) else {}
    current = {}
    for name, fingerprint in captured.items():
        if not permitted(plan, name):
            continue
        if name in LOCAL_TOOLS:
            description, schema = LOCAL_TOOLS[name]
            params = schema.model_json_schema()
            if tool_contract(plan, name) == fingerprint:
                current[name] = (description, params, fingerprint, None)
        elif name in remote and digest(remote[name][1]) == fingerprint:
            view, schema = remote[name]
            current[name] = (schema.get("description", "")[:300], schema["input_schema"], fingerprint, view)
    return current


def save_load(instance, category, name, fingerprint):
    instance.loaded = {**instance.loaded, category: {**instance.loaded[category], name: fingerprint}}


def invocation_refs(session, owner, run):
    prefix = f"subagent:{owner['task_id']}:v{owner['task_version']}:"
    return list(session.scalars(select(ToolInvocation).where(
        ToolInvocation.plan_id == run.plan_id, ToolInvocation.logical_call_id.startswith(prefix),
        ToolInvocation.status == "succeeded")))


def authorized_material(session, plan, run, owner, ref):
    allowed = set(run.resolved_inputs.get("material_refs", []))
    allowed.update(ref for call in invocation_refs(session, owner, run) for ref in call.provenance_ids)
    allowed.update(ref for call in invocation_refs(session,owner,run) for ref in (call.result or {}).get("evidence_ids",()))
    require(ref in allowed, "not_found", "引用不在当前任务的冻结材料范围")
    return subagents.material(session, plan, ref)


def _read_frozen(session, plan, run, owner, ref, allowed_kinds, offset=0):
    kind, row = authorized_material(session, plan, run, owner, ref)
    require(kind in allowed_kinds, "contract_violation", "引用类型不符合该工具")
    if kind == "prv":
        return {"ref": ref, "locator": row.locator, "value": row.raw_result, "snippet": row.snippet}
    if kind=="ev":
        from finance_multiagent.provenance.evidence import read_item
        return read_item(session,row)
    if kind == "art" and "/review/" in row.logical_id:
        from finance_multiagent.services.result_exports import artifact_access
        artifact_access(session, row)
        require((row.size_bytes or 0) <= 700000, "payload_too_large", "审核材料超出读取上限")
        text = read_artifact(row).decode("utf-8")
        require(offset < len(text), "invalid_argument", "审核材料偏移量无效")
        end = min(offset + 12000, len(text))
        return {"ref":ref, "offset":offset, "next_offset":end if end < len(text) else None,
                "text":text[offset:end]}
    require(offset == 0 and (row.size_bytes or 0) <= 128_000,
            "payload_too_large", "冻结材料不支持该偏移量或内容过长")
    if kind == "file":
        require(permitted(plan, "files.read", capability="files"), "permission_denied", "工作区附件读取未获授权")
        from ...workspace.workspace_files import invoke
        return invoke(session, plan.workspace_id, "files.read", {"file_id": ref, "sha256": row.sha256})
    return {"ref": ref, "text": read_artifact(row).decode("utf-8", errors="replace")[:24000]}


def local_call(session, owner, plan, task, run, role, name, raw):
    payload = LOCAL_TOOLS[name][1].model_validate(raw)
    if isinstance(payload, Write):
        from ..planning.plan_executor import write_artifact
        output = write_artifact(session, plan, task, run, "subagent/" + payload.label, payload.content,
                                kind="analysis", mime="application/json")
        return {"artifact_ref": output}
    if isinstance(payload, Check):
        # Only the runtime can attach this outcome to a reviewer result.
        kind, evidence = authorized_material(session, plan, run, owner, payload.ref)
        if payload.kind == "exists":
            outcome = "matched"
        elif kind=="ev":
            from finance_multiagent.provenance.evidence import read_item
            outcome = compare_value(read_item(session,evidence).get("value"),payload.path,payload.expected)
        elif kind != "prv":
            outcome = "unverifiable"
        else:
            outcome = compare_value(evidence.raw_result, payload.path, payload.expected)
        return {"ref": payload.ref, "kind": payload.kind, "outcome": outcome, "path": payload.path}
    return _read_frozen(session, plan, run, owner, payload.ref,
                        {"prv","ev"} if name == "evidence.read" else {"file", "art"}, payload.offset)


def invoke(owner, payload, *, registry):
    identity = tool_call_id.get()
    require(identity, "contract_violation", "缺少子任务工具调用身份")
    logical = f"subagent:{owner['task_id']}:v{owner['task_version']}:{digest(identity)[7:]}"
    signature = digest(payload.arguments)
    with session_factory()() as s:
        plan, task, run, instance, _, role = task_scope(s, owner)
        selected = live_tools(s, plan, instance).get(payload.name)
        require(selected and instance.loaded["tools"].get(payload.name) == selected[2],
                "permission_denied", "工具尚未加载或已撤权")
        _, schema, _, view = selected
        try:
            validate(payload.arguments, schema, registry=Registry())
        except SchemaError as exc:
            raise DomainError("contract_violation", "调用参数不符合工具 Schema") from exc
        prior = s.scalar(select(ToolInvocation).where(ToolInvocation.plan_id == plan.id,
                ToolInvocation.logical_call_id == logical).order_by(ToolInvocation.attempt.desc()).limit(1))
        attempt = 1
        if prior:
            require(prior.params_hash == signature and prior.tool == payload.name,
                    "idempotency_conflict", "相同调用的输入已变化")
            if prior.status == "succeeded":
                from finance_multiagent.provenance.evidence import require_receipts
                require_receipts(s,prior.provenance_ids)
                from finance_multiagent.provenance.evidence import run_content
                return run_content(s, run, prior.result)
            from ..ptc.ptc_runtime import python_retryable
            require(python_retryable(prior), "unknown_call", "已有调用结果尚待核实")
            attempt = prior.attempt + 1
        budget.check_time(s, plan)
        from ..ptc.ptc_runtime import charge
        budget.hold(s, plan.id, "tool_calls", charge(logical, attempt), 1)
        call = ToolInvocation(id=new_uuid(), workspace_id=plan.workspace_id, plan_id=plan.id, task_run_id=run.id,
            logical_call_id=logical, attempt=attempt, tool=payload.name, params_hash=signature, status="running",
            provenance_ids=[], created_at=now())
        s.add(call)
        root.emit(s, plan.id, "invocation.started", {"invocation_id": str(call.id), "task_id": str(task.id)})
        if payload.name == PYTHON_TOOL:
            python = PythonProgram.model_validate(payload.arguments)
            for ref in python.input_refs:
                authorized_material(s, plan, run, owner, ref)
        elif view is None:
            result = local_call(s, owner, plan, task, run, role, payload.name, payload.arguments)
            require(len(json.dumps(result, ensure_ascii=False, default=str)) <= 64_000,
                    "payload_too_large", "材料超过允许的回传长度")
            finish_call(s, call, result)
            s.commit()
            return result
        s.commit()

    if payload.name == PYTHON_TOOL:
        from ..ptc.ptc_runtime import python_call
        return python_call(owner, call, python)

    marker = INVOCATION.set(call.id)
    try:
        with session_factory()() as io:
            raw = registry.call(io, connector_name=view.server_id, original_name=view.original_name,
                params=payload.arguments, workspace_id=plan.workspace_id, plan_id=plan.id, task_run_id=run.id,
                turn_id=None, thread_id=plan.origin_thread_id, agent=role.id, tool_call_id=str(call.id),
                fresh=bool(plan.orchestration["constraints"].get("fresh")))
    except Exception as exc:
        with session_factory()() as s:
            from ..roots.branch_runtime import guard
            guard(s, owner, settle=True)
            held = s.get(ToolInvocation, call.id)
            held.status, held.error = "unknown", getattr(exc, "code", "upstream_unavailable")
            s.commit()
        raise DomainError("unknown_call", "外部调用结果待核对") from exc
    finally:
        INVOCATION.reset(marker)

    from ..roots.branch_runtime import guard
    from ...core.ids import decode_id
    with session_factory()() as s:
        guard(s, owner, settle=True)
        call = s.get(ToolInvocation, call.id)
        public = raw.get("provenance_id")
        record = s.get(ProvenanceRecord, decode_id("prv", public)) if public else None
        require(record and record.invocation_id == call.id and record.task_run_id == run.id
                and record.plan_id == plan.id and record.workspace_id == plan.workspace_id,
                "provenance_write_failed", "外部结果缺少本次授权调用的证据")
        call.provenance_ids = [public]
        result = {k: raw[k] for k in ("provenance_id","evidence_ids","status","result_artifact_ref","preview_head") if k in raw}
        finish_call(s, call, result)
        s.commit()
        return result


def finish_call(session, call, result):
    call.status, call.result, call.completed_at = "succeeded", result, now()
    budget.settle(session, call.plan_id, "tool_calls", call.logical_call_id, 1)
    root.emit(session, call.plan_id, "invocation.succeeded", {"invocation_id": str(call.id)})


def instance_tools(owner, *, registry):
    def search_tools(payload):
        with session_factory()() as s:
            plan, _, _, instance, _, _ = task_scope(s, owner)
            return [{"name": name, "description": info[0]} for name, info in live_tools(s, plan, instance).items()
                    if matches(payload.query, {"name": name, "description": info[0]})][:30]

    def load_tool(payload):
        with session_factory()() as s:
            plan, _, _, instance, _, _ = task_scope(s, owner)
            selected = live_tools(s, plan, instance).get(payload.name)
            require(selected, "permission_denied", "当前未授权该工具")
            save_load(instance, "tools", payload.name, selected[2])
            s.commit()
            return {"name": payload.name, "schema": selected[1]}

    def search_skills(payload):
        with session_factory()() as s:
            plan, _, _, instance, _, role = task_scope(s, owner)
            frozen = instance.effective_grant["skills"]
            return skill_cards(available_skills(s, plan, frozen, role.id, pins=frozen), payload.query)

    def load_skill(payload):
        with session_factory()() as s:
            plan, _, _, instance, _, role = task_scope(s, owner)
            frozen = instance.effective_grant["skills"]
            selected = available_skills(s, plan, [payload.name], role.id, pins=frozen).get(payload.name)
            require(selected, "permission_denied", "Skill 未授权、已撤权或版本已变化")
            result = skill_text(*selected, payload)
            save_load(instance, "skills", payload.name, result["fingerprint"])
            s.commit()
            return result

    return [
        wrapped("tool_search", "搜索本任务获准能力", Search, search_tools),
        wrapped("tool_load", "加载本任务工具 Schema", Name, load_tool),
        wrapped("tool_call", "执行已加载且仍有权使用的工具", Invoke, lambda payload: invoke(owner, payload, registry=registry)),
        wrapped("skill_search", "搜索本任务 Skill 简介", Search, search_skills),
        wrapped("skill_load", "加载本任务的指定版本 Skill 正文或参考资料", LoadSkill, load_skill),
    ]

