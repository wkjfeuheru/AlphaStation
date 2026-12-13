"""Discover and invoke only the capabilities granted to a specific execution."""
from finance_multiagent.application.sources.contracts import source_tool
from finance_multiagent.application.compat.profiles import profile_for_plan
from decimal import Decimal, InvalidOperation
from fnmatch import fnmatchcase
import json
from typing import Literal

from jsonschema import ValidationError as SchemaError, validate
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from referencing import Registry
from sqlalchemy import select

from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
from finance_multiagent.application.workspaces.tools import SPECS
from finance_multiagent.harness.tools.catalog import ToolSet
from finance_multiagent.harness.runtime.invocations import tool_call_id
from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.orchestration import Bundle
from finance_multiagent.infrastructure.persistence.models.orchestration import Skill
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.infrastructure.persistence.models.subagents import SubagentDispatch
from finance_multiagent.infrastructure.persistence.models.subagents import SubagentInstance
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.research import root_state as root
from finance_multiagent.application.research import skill_bundles as skills
from finance_multiagent.application.research import roles as roles
from finance_multiagent.application.research import delegation as subagents
from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
from finance_multiagent.harness.runtime.ownership import INVOCATION
from finance_multiagent.harness.ports.sandbox import PYTHON_TOOL
from finance_multiagent.harness.ports.sandbox import PythonProgram
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest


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


from finance_multiagent.harness.capabilities.ptc.middleware import ExecuteCode

LOCAL_TOOLS = {
    "execute_code": ("在隔离沙箱编排获准工具", ExecuteCode),
    **SPECS,
    "review.check": ("执行引用存在性或冻结数值对照，返回确定性结果", Check),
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
    from finance_multiagent.application.research.root_worker import spec
    from finance_multiagent.application.research.execution import surface
    agent = spec(plan)
    agent.skill_binding = None
    # A missing explicit root grant must never fall back to a whole profile.
    if not (agent.tool_grant or {}).get("capabilities"):
        return {}
    return {view.qualified_name: (view, schema) for view, schema in surface(session, agent)}


def available_skills(session, plan, names, role_id, *, pins=None):
    names = [name for name in names if permitted(plan, name, capability="skill")]
    if not names:
        return {}
    rows = session.execute(select(Skill, Bundle).join(Bundle, Bundle.id == Skill.current_bundle_id)
                           .where(Skill.name.in_(names), Skill.status == "enabled"))
    found = {}
    for row, bundle in rows:
        if pins is not None and row.name not in pins:
            continue
        if (bundle.status == "current" and role_id in bundle.manifest.get("allowed_profiles", [])
                and (pins is None or pins[row.name] == bundle.fingerprint)
                and all(permitted(plan, cap, capability=cap)
                        for cap in bundle.manifest["required_capabilities"])):
            found[row.name] = (row, bundle)
    return found


def permitted(plan, name, *, capability=None):
    grant = plan.root_spec["tool_grant"]
    return ((capability is None or capability in grant.get("capabilities", ()))
            and not any(fnmatchcase(name, pattern) for pattern in grant.get("deny", ())))


def ptc_enabled(plan, name, *, child=False):
    """Narrow discovery to the current role and task; execution rechecks live grants."""
    profile = profile_for_plan(plan)
    return bool((profile.child_ptc if child else profile.ptc)
                and not plan.orchestration["constraints"].get("no_code")
                and permitted(plan, name) and permitted(plan, "execute_code")
                and not any(fnmatchcase(name, pattern)
                            for pattern in plan.root_spec["tool_grant"].get("ask", ())))


def tool_contract(plan, name):
    if name == "execute_code":
        from finance_multiagent.application.runtime import sandbox
        images = sandbox().images
        image = images().get("javascript")
        if not profile_for_plan(plan).child_ptc or not image:
            return None
        return digest({"schema": ExecuteCode.model_json_schema(), "image": image})
    if name == PYTHON_TOOL:
        from finance_multiagent.application.runtime import sandbox
        images = sandbox().images
        image = images().get("python")
        if plan.orchestration["constraints"].get("no_code") or not image:
            return None
        return digest({"schema":PythonProgram.model_json_schema(), "image":image})
    return digest(LOCAL_TOOLS[name][1].model_json_schema())


def effective(session, plan, registration):
    role = roles.active(registration.role_id, registration.role_fingerprint)
    live = remote_tools(session, plan) if set(registration.grant["tools"]).intersection(roles.REMOTE) else {}
    eligible = LOCAL_TOOLS.keys() | (live.keys() & roles.REMOTE & set(role.tools))
    names = {name for name in registration.grant["tools"] if name in eligible and permitted(plan, name)}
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


def planner_tools(owner, phase, *, mode=None):
    from finance_multiagent.application.sources.contracts import approved_tools
    with session_factory()() as session:
        current, _ = root.guard(session, owner)
        profile = profile_for_plan(current)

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
            allow = approved_tools() if profile_for_plan(plan).ptc else set()
            items = [] if not profile_for_plan(plan).delegate else [
                {"kind": "role", **roles.card(role)} for role in roles.catalog().values() if role.enabled]
            items.extend({"kind": "tool", "name": name, "description": schema.get("description", "")[:300],
                          "ptc_available": name in allow and ptc_enabled(plan, name)}
                         for name, (_, schema) in remote_tools(s, plan).items())
            return [item for item in items if matches(payload.query, item)][:30]

    def load_tool(payload):
        with session_factory()() as s:
            plan, _ = root.guard(s, owner)
            if payload.name == PYTHON_TOOL and profile_for_plan(plan).ptc and tool_contract(plan, PYTHON_TOOL):
                require(permitted(plan, PYTHON_TOOL), "permission_denied", "Python 计算未授权")
                return {"name":payload.name,"schema":PythonProgram.model_json_schema()}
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
    ] if profile.delegate else []
    native = []
    with session_factory()() as session:
        plan, _ = root.guard(session, owner)
        for name, (view, schema) in remote_tools(session, plan).items():
            def invoke_remote(raw, selected=view):
                from finance_multiagent.application.research.execution import REGISTRY
                from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
                marker = ROOT_OWNER.set(owner)
                try:
                    with session_factory()() as connection:
                        current, _ = root.guard(connection, owner)
                        allowed = remote_tools(connection, current).get(selected.qualified_name)
                        require(allowed and allowed[0] == selected, "permission_denied", "数据工具已撤权或契约已变化")
                        result = REGISTRY.call(connection, connector_name=selected.server_id, expected_view=selected,
                            original_name=selected.original_name, params=raw, workspace_id=current.workspace_id,
                            plan_id=current.id, task_run_id=None, turn_id=None, thread_id=current.origin_thread_id,
                            agent="leader", tool_call_id=tool_call_id.get(),
                            fresh=bool(current.orchestration["constraints"].get("fresh")))
                        if result.get("financial_facts"):
                            # Put verified bindings before excerpts so preview truncation preserves their IDs.
                            result = {"financial_facts":result["financial_facts"], **result}
                        return json.dumps(result, ensure_ascii=False, default=str)
                finally:
                    ROOT_OWNER.reset(marker)
            native.append(source_tool(name, schema.get("description", name), schema["input_schema"], invoke_remote,
                                      view=view, ptc_enabled=ptc_enabled(plan, name)))
    from finance_multiagent.application.research.root_worker import durable_tools
    native = durable_tools(native, owner)
    return [*dispatch_tools, *native,
        wrapped("tool_search", "搜索可用角色及工具简介", Search, search_tools),
        wrapped("tool_load", "加载授权工具的参数 Schema", Name, load_tool),
        wrapped("skill_search", "搜索授权 Skill 简介", Search, search_skills),
        wrapped("skill_load", "加载指定版本的 Skill 正文或参考资料", LoadSkill, load_skill),
    ]


def task_scope(session, owner):
    from finance_multiagent.application.research.branches import guard
    plan, task, run = guard(session, owner)
    instance = session.scalar(select(SubagentInstance).where(SubagentInstance.task_run_id == run.id)
                              .execution_options(populate_existing=True))
    require(instance and instance.depth == 1 and profile_for_plan(plan).delegate,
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
        elif name in roles.REMOTE and name in remote and digest(remote[name][1]) == fingerprint:
            view, schema = remote[name]
            current[name] = (schema.get("description", "")[:300], schema["input_schema"], fingerprint, view)
    return current


def save_load(instance, category, name, fingerprint):
    instance.loaded = {**instance.loaded, category: {**instance.loaded[category], name: fingerprint}}


def invocation_refs(session, owner, run):
    prefix = f"subagent:{owner['task_id']}:v{owner['task_version']}:"
    calls = list(session.scalars(select(ToolInvocation).where(
        ToolInvocation.plan_id == run.plan_id, ToolInvocation.logical_call_id.startswith(prefix),
        ToolInvocation.status == "succeeded")))
    from types import SimpleNamespace
    from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
    scope = f"task:{owner['task_id']}:v{owner['task_version']}"
    calls.extend(SimpleNamespace(id=call.id, tool=call.tool, result=call.result,
                                provenance_ids=call.state.get("receipts", []))
                 for call in session.scalars(select(WorkspaceToolCall).where(
                     WorkspaceToolCall.workspace_id == run.workspace_id,
                     WorkspaceToolCall.scope == scope, WorkspaceToolCall.status == "succeeded")))
    return calls


def authorized_material(session, plan, run, owner, ref):
    calls = invocation_refs(session, owner, run)
    own_files = {value for call in calls for value in (call.result or {}).get("file_ids", [])}
    if ref in own_files:
        from finance_multiagent.infrastructure.persistence.models.models import File
        from finance_multiagent.shared.ids import decode_id
        from finance_multiagent.application.provenance.evidence import require_receipts
        from finance_multiagent.application.provenance.evidence import source_receipts
        row = session.get(File, decode_id("file", ref))
        require(row and row.workspace_id == plan.workspace_id, "not_found", "产出文件不可访问")
        require_receipts(session, source_receipts(session, [ref], plan.workspace_id))
        return "file", row
    allowed = set(run.resolved_inputs.get("material_refs", []))
    allowed.update(ref for call in calls for ref in call.provenance_ids)
    allowed.update(ref for call in calls for ref in (call.result or {}).get("evidence_ids", ()))
    allowed.update(item["artifact_id"] for call in calls
                   for item in (call.result or {}).get("artifact_refs", []) if isinstance(item, dict))
    require(ref in allowed, "not_found", "引用不在当前任务的冻结材料范围")
    return subagents.material(session, plan, ref)


def _read_frozen(session, plan, run, owner, ref, allowed_kinds, offset=0):
    kind, row = authorized_material(session, plan, run, owner, ref)
    require(kind in allowed_kinds, "contract_violation", "引用类型不符合该工具")
    if kind == "prv":
        return {"ref": ref, "locator": row.locator, "value": row.raw_result, "snippet": row.snippet}
    if kind=="ev":
        from finance_multiagent.application.provenance.evidence import read_item
        return read_item(session,row)
    if kind == "art" and "/review/" in row.logical_id:
        from finance_multiagent.application.delivery.results.exports import artifact_access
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
        from finance_multiagent.application.workspaces.tool_files import invoke
        return invoke(session, plan.workspace_id, "files.read", {"file_id": ref, "sha256": row.sha256})
    return {"ref": ref, "text": read_artifact(row).decode("utf-8", errors="replace")[:24000]}


def local_call(session, owner, plan, task, run, role, name, raw):
    payload = LOCAL_TOOLS[name][1].model_validate(raw)
    if isinstance(payload, Write):
        from finance_multiagent.application.delivery.artifacts import write_artifact
        output = write_artifact(session, plan, task, run, "subagent/" + payload.label, payload.content,
                                kind="analysis", mime="application/json")
        return {"artifact_ref": output}
    if isinstance(payload, Check):
        # Only the runtime can attach this outcome to a reviewer result.
        kind, evidence = authorized_material(session, plan, run, owner, payload.ref)
        if payload.kind == "exists":
            outcome = "matched"
        elif kind=="ev":
            from finance_multiagent.application.provenance.evidence import read_item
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
        from finance_multiagent.infrastructure.persistence.tool_receipts import begin
        call, fresh = begin(s, plan, run, logical, payload.name, payload.arguments)
        if not fresh:
            require(call.status == "succeeded", "unknown_call", "已有调用结果尚待核实")
            from finance_multiagent.application.provenance.evidence import require_receipts
            from finance_multiagent.application.provenance.evidence import run_content
            require_receipts(s, call.provenance_ids)
            return run_content(s, run, call.result)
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
        from finance_multiagent.application.research.programs import python_call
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
            from finance_multiagent.application.research.branches import guard
            guard(s, owner, settle=True)
            held = s.get(ToolInvocation, call.id)
            held.status, held.error = "unknown", getattr(exc, "code", "upstream_unavailable")
            s.commit()
        raise DomainError("unknown_call", "外部调用结果待核对") from exc
    finally:
        INVOCATION.reset(marker)

    from finance_multiagent.application.research.branches import guard
    from finance_multiagent.shared.ids import decode_id
    with session_factory()() as s:
        guard(s, owner, settle=True)
        call = s.get(ToolInvocation, call.id)
        public = raw.get("provenance_id")
        record = s.get(ProvenanceRecord, decode_id("prv", public)) if public else None
        require(record and record.invocation_id == call.id and record.task_run_id == run.id
                and record.plan_id == plan.id and record.workspace_id == plan.workspace_id,
                "provenance_write_failed", "外部结果缺少本次授权调用的证据")
        call.provenance_ids = [public]
        result = {k: raw[k] for k in ("provenance_id","evidence_ids","financial_facts","cache_hit","status","result_artifact_ref","preview_head") if k in raw}
        finish_call(s, call, result)
        s.commit()
        return result


def finish_call(session, call, result):
    from finance_multiagent.infrastructure.persistence.tool_receipts import finish
    finish(session, call, "succeeded", result=result)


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

    discovery = [
        wrapped("tool_search", "搜索本任务获准能力", Search, search_tools),
        wrapped("tool_load", "加载本任务工具 Schema", Name, load_tool),
        wrapped("skill_search", "搜索本任务 Skill 简介", Search, search_skills),
        wrapped("skill_load", "加载本任务的指定版本 Skill 正文或参考资料", LoadSkill, load_skill),
    ]
    from finance_multiagent.application.workspaces.tools import for_owner
    core = for_owner(owner)
    def source():
        with session_factory()() as session:
            plan, _, _, instance, _, _ = task_scope(session, owner)
            entries = live_tools(session, plan, instance)
        native = []
        for name, (description, schema, _, view) in entries.items():
            if name in roles.CORE or name == "execute_code":
                continue
            def execute_native(raw, tool_name=name):
                try:
                    return json.dumps(invoke(owner, Invoke(name=tool_name, arguments=raw), registry=registry),
                                      ensure_ascii=False, default=str)
                except DomainError as exc:
                    return json.dumps({"error": exc.code, "message": exc.message}, ensure_ascii=False)
            native.append(source_tool(name, description, schema, execute_native, view=view, receipt_policy="backend",
                                      ptc_enabled="execute_code" in entries and ptc_enabled(plan, name, child=True)))
        return [*(tool for tool in core if tool.name in entries), *discovery, *native]
    return ToolSet(source(), refresh=source, on_load=lambda name: load_tool(Name(name=name)))

