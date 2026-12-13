import json
import re
import time

from sqlalchemy import select
from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
from finance_multiagent.harness.runtime.launcher import TurnCancelled
from finance_multiagent.harness.capabilities.telemetry.service import resolve_id
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.infrastructure.persistence.models.orchestration import Bundle
from finance_multiagent.infrastructure.persistence.models.orchestration import Skill
from finance_multiagent.infrastructure.persistence.models.orchestration import Workflow
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.research import plans
from finance_multiagent.application.finance import calculation as pure_calculation
from finance_multiagent.infrastructure.persistence.idempotency import find_receipt
from finance_multiagent.infrastructure.persistence.idempotency import save_receipt
from finance_multiagent.shared.serialization import digest


def discovery(selected=None):
    def invoke(_args):
        with session_factory()() as session:
            rows = session.scalars(select(Skill).where(Skill.status == "enabled").order_by(Skill.name))
            manifest = []
            for row in rows:
                card = {"name": row.name, "kind": row.kind, "description": row.description,
                        "references": row.references, "allowed_profiles": row.allowed_profiles}
                if row.workflow_name:
                    if selected and selected["name"] == row.name:
                        fingerprint = selected["fingerprint"]
                    else:
                        fingerprint = session.get(Bundle, row.current_bundle_id).fingerprint
                    workflow = session.scalar(select(Workflow).where(
                        Workflow.skill_name == row.name, Workflow.skill_fingerprint == fingerprint))
                    if workflow:
                        card["optional_task_keys"] = workflow.parsed.get("optional_task_ids", [])
                manifest.append(card)
        return json.dumps(manifest, ensure_ascii=False)

    return ToolCall(
        "skill_discover", "发现已启用的研究技能和适用范围", {"type": "object", "properties": {}}, invoke
    )


def recovered_plans(session, turn, should_stop):
    """Reattach side effects committed by an interrupted earlier attempt of this turn."""
    from finance_multiagent.infrastructure.persistence.models.models import ApiIdempotency

    receipts = dict(session.execute(select(ApiIdempotency.request_hash, ApiIdempotency.response_json).where(
        ApiIdempotency.actor_id == encode_id("tu", turn.id), ApiIdempotency.path.in_(["internal/plan.create", "internal/research.admit"]),
    )).all())
    summaries = []
    for ack in receipts.values():
        plan = session.get(Plan, decode_id("pl", ack["plan_id"]))
        if plan is None:
            continue
        detail = {"plan_id": ack["plan_id"], "title": plan.title, "status": plan.status}
        if plan.source == "direct":
            detail["result"] = json.loads(_direct_result(ack["plan_id"], should_stop))
        summaries.append(detail)
    return receipts, summaries


def admit_turn(turn, *, tool_execution=None):
    from uuid import UUID
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.application.research.admission import admit
    from finance_multiagent.application.conversations.queue import guard_write
    raw = turn.input_json or {}
    scope, path = encode_id('tu', turn.id), 'internal/research.admit'
    body = {'workspace_id': encode_id('ws', turn.workspace_id),
            'origin_thread_id': encode_id('th', turn.thread_id), 'objective': raw.get('content'),
            'file_refs': raw.get('attachments') or [], 'skill_refs': turn.requested_skill_refs or [],
            'constraints': raw.get('constraints') or {}, 'requested_mode': raw.get('requested_mode')}
    if tool_execution:
        body['tool_execution'] = tool_execution
    fingerprint = digest(body).removeprefix('sha256:')
    with session_factory()() as session:
        guard_write(session, turn, turn.lease_token)
        prior = find_receipt(session, scope, path, scope, fingerprint, durable=True)
        if prior:
            return prior.response_json
        marker = actor_id.set(UUID(raw['initiator_id'])) if raw.get('initiator_id') else None
        try:
            plan = revise_turn(session, turn, body, scope) or admit(session, body, turn_id=turn.id)
        finally:
            if marker is not None:
                actor_id.reset(marker)
        result = {'plan_id': encode_id('pl', plan.id), 'status': plan.status, 'execution_mode': plan.execution_mode,
                  'routing_status': plan.orchestration['routing'], 'reason': plan.mode_rationale}
        save_receipt(session, scope, path, scope, fingerprint, 201, result, durable=True)
        session.commit()
        return result


def revise_turn(session, turn, body, key):
    from finance_multiagent.infrastructure.persistence.models import delivery
    from finance_multiagent.application.accounts.access import current_user
    from finance_multiagent.application.delivery.results.service import request_revision
    from finance_multiagent.shared.errors import require
    objective = body["objective"] or ""
    references = set(re.findall(r"\brv_[0-9a-fA-F]{32}\b", objective))
    revise = re.search(r"修订|修正|更新|修改|补充", objective)
    same_thread = re.search(r"上一版|前一版|这份报告|当前成果|上次的研报|这版成果", objective)
    if not revise or not (references or same_thread):
        return None
    require(len(references) <= 1, "invalid_argument", "请指出要修订的一个成果版本")
    query = select(delivery.ResultVersion, Plan).join(Plan, Plan.id == delivery.ResultVersion.plan_id).where(
        Plan.origin_thread_id == turn.thread_id, delivery.ResultVersion.workspace_id == turn.workspace_id,
        select(delivery.DeliveryRecord.id).where(delivery.DeliveryRecord.result_version_id == delivery.ResultVersion.id,
                                                 delivery.DeliveryRecord.status == "complete").exists())
    if references:
        query = query.where(delivery.ResultVersion.id == decode_id("rv", references.pop()))
    else:
        lineages = select(delivery.ResultVersion.logical_id).select_from(delivery.ResultVersion).join(
            Plan, Plan.id == delivery.ResultVersion.plan_id).where(Plan.origin_thread_id == turn.thread_id,
            select(delivery.DeliveryRecord.id).where(delivery.DeliveryRecord.result_version_id == delivery.ResultVersion.id,
                                                      delivery.DeliveryRecord.status == "complete").exists())
        require(len(list(session.scalars(lineages.distinct().limit(2)))) == 1,
                "invalid_argument", "请提供本会话要修订的成果版本 ID")
    target = session.execute(query.order_by(delivery.ResultVersion.version.desc()).limit(1)).first()
    require(target, "not_found", "请提供本会话已交付的成果版本 ID")
    result, plan = target
    next_plan, _ = request_revision(session, result, plan, current_user(session),
        {"content": objective[:8000], "constraints": body["constraints"], "file_refs": body["file_refs"]},
        key, turn_id=turn.id)
    return next_plan


def routed_research_tool(turn, should_stop):
    def invoke(_args):
        if should_stop():
            raise TurnCancelled()
        admission = admit_turn(turn)
        if admission.get('execution_mode') == 'direct':
            admission = {**admission, **json.loads(_direct_result(admission['plan_id'], should_stop, wait_seconds=8))}
        return json.dumps(admission, ensure_ascii=False)
    return ToolCall('plan_create', '将当前用户请求提交研究路由，返回研究编号和受理状态',
                    {'type': 'object', 'properties': {}, 'additionalProperties': False}, invoke)


def _plan_submitter(turn, should_stop, recovered, *, calculator=False):
    retry_mode = None
    turn_id = turn.id
    token = getattr(turn, "lease_token", None)
    scope = encode_id("tu", turn_id)
    workspace = encode_id("ws", turn.workspace_id)
    thread = encode_id("th", turn.thread_id)
    binding = turn.skill_binding
    refs = [{"name": binding["name"], "fingerprint": binding["fingerprint"]}] if binding else []
    path = "internal/plan.create"

    def invoke(args):
        nonlocal retry_mode
        if should_stop():
            raise TurnCancelled()
        source = args.get("execution_mode", "direct")
        body = {
            k: v
            for k, v in args.items()
            if k
            in {
                "template",
                "tasks",
                "evaluator_task_key",
                "completion_policy",
                "activated_optional_task_keys",
                "title",
            }
        }
        inputs = dict(args.get("inputs") or {})
        inputs.update({k: args[k] for k in ("ticker", "as_of", "question") if args.get(k)})
        attachments = ((getattr(turn, "input_json", None) or {}).get("attachments") or [])
        if attachments and not calculator:
            inputs["attachments"] = attachments
        body.update(
            workspace_id=workspace,
            origin_thread_id=thread,
            source=source,
            mode_rationale=args.get("mode_rationale"),
            inputs=inputs,
            skill_refs=[] if calculator else refs,
        )
        try:
            if inputs.get("direct_mode") == pure_calculation.MODE and not calculator:
                raise DomainError("execution_mode_forbidden", "用户给定数值的计算请调用 calculator")
            key = resolve_id(tool="plan.create", args=args, turn_id=turn_id)
            fingerprint = digest(args).removeprefix("sha256:")
            with session_factory()() as session:
                if token is not None:
                    from finance_multiagent.application.conversations.queue import guard_write

                    guard_write(session, turn, token)
                receipt = find_receipt(session, scope, path, key, fingerprint, durable=True)
                if receipt is not None:
                    ack = receipt.response_json
                else:
                    if retry_mode and source != retry_mode:
                        raise DomainError("execution_mode_forbidden", "请修正原执行模式的参数")
                    ack = (recovered or {}).get(fingerprint)
                    if ack is None:
                        plan = plans.create(session, body, turn_id=turn_id)
                        ack = {"ok": True, "plan_id": encode_id("pl", plan.id), "status": plan.status}
                    save_receipt(session, scope, path, key, fingerprint, 201, ack, durable=True)
                    session.commit()
        except DomainError as exc:
            if exc.code == "direct_task_invalid":
                retry_mode = "direct"
            return json.dumps(
                {"ok": False, "error": exc.code, "message": exc.message, "details": exc.details},
                ensure_ascii=False,
            )
        if source != "direct":
            return json.dumps(ack)
        return _direct_result(ack["plan_id"], should_stop)

    return invoke


def make_calculator_tool(turn, should_stop, *, recovered=None):
    submit = _plan_submitter(turn, should_stop, recovered, calculator=True)

    def invoke(args):
        return submit({"execution_mode": "direct", "mode_rationale": "按用户输入计算",
                       "inputs": {"direct_mode": pure_calculation.MODE, "calculation": args}})

    return ToolCall(
        "calculator", "计算用户本条消息已给出的数值。按运算顺序逐字摘录操作数，包含正负号、百分号和单位。",
        {"type": "object", "additionalProperties": False, "required": ["operation", "values"],
         "properties": {
             "operation": {"type": "string", "enum": list(pure_calculation.OPERATIONS)},
             "values": {"type": "array", "minItems": 2, "maxItems": 64, "items": {"type": "string"}},
         }}, invoke,
    )


def make_plan_tool(turn, should_stop, *, recovered=None):
    return ToolCall(
        "plan_create",
        "创建研究计划。普通取数选 direct，多步独立分工选 delegated，标准研报选 workflow。",
        {
            "type": "object",
            "properties": {
                "execution_mode": {"type": "string", "enum": ["direct", "delegated", "workflow"]},
                "mode_rationale": {"type": "string"},
                "question": {"type": "string"},
                "ticker": {"type": "string"},
                "as_of": {"type": "string"},
                "template": {"type": "string"},
                "evaluator_task_key": {"type": "string"},
                "inputs": {
                    "type": "object",
                    "properties": {
                        "focus": {"type": "string", "description": "整项研究共享的关注重点"},
                    },
                    "additionalProperties": True,
                },
                "tasks": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "仅 delegated 填写。direct 和 workflow 必须省略。每项声明 task_key, kind, profile, skill, brief, deps, input_bindings, outputs_spec。验收节点声明 verdict。",
                },
                "activated_optional_task_keys": {"type": "array", "items": {"type": "string"}},
                "completion_policy": {"type": "object"},
            },
            "required": ["execution_mode", "mode_rationale"],
        },
        _plan_submitter(turn, should_stop, recovered),
    )


def _direct_result(public, should_stop, *, wait_seconds=None):
    plan_id = decode_id("pl", public)
    deadline = time.monotonic() + wait_seconds if wait_seconds is not None else None
    with session_factory()() as session:
        while True:
            plan = session.get(Plan, plan_id, populate_existing=True)
            if plan.status not in {"planned", "running"}:
                break
            if deadline is not None and (time.monotonic() >= deadline or plan.execution_mode != 'direct'):
                return json.dumps({'ok': False, 'plan_id': public, 'status': plan.status,
                                   'message': '研究仍在执行' if plan.execution_mode == 'direct' else plan.mode_rationale}, ensure_ascii=False)
            session.commit()
            if should_stop():
                plan = plans.locked(session, plan_id)
                if plan.status in {"planned", "running", "waiting"}:
                    plans.cancel(session, plan, "来源回合取消")
                    session.commit()
                raise TurnCancelled()
            time.sleep(0.25)
        if getattr(plan, 'runtime_version', 1) == 2:
            from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
            run = session.get(PlanRun, plan.current_plan_run_id) if plan.current_plan_run_id else None
            task_error = None
        else:
            task = plans.task_rows(session, plan)[0]
            run = session.get(TaskRun, task.current_task_run_id) if task.current_task_run_id else None
            task_error = task.last_error
        ports = (run.output_ports or {}) if run else {}
        from finance_multiagent.application.delivery.results.service import public_run_ports
        if (getattr(plan, 'orchestration', None) or {}).get("delivery"):
            ports = public_run_ports(session, plan, ports, run=run) or {}
        ok = plan.status == "succeeded"
        message = (run.error if run else None) or task_error
        extra = {}
        delivery_result = ports.get("result_version_id")
        if ok and delivery_result:
            from finance_multiagent.infrastructure.persistence.models.delivery import DeliveryRecord
            rows = session.scalars(select(DeliveryRecord).where(
                DeliveryRecord.result_version_id == decode_id("rv", delivery_result)))
            extra = {"result_version_id": delivery_result,
                     "delivery_status": "complete" if any(row.status == "complete" for row in rows) else "incomplete"}
            if extra["delivery_status"] == "incomplete":
                message = "研究审核已通过，仍有约定交付项或用途确认待完成"
        if ok and (plan.inputs or {}).get("direct_mode") == pure_calculation.MODE:
            ref = pure_calculation.receipt_reference(ports)
            if run and run.status == "succeeded" and ref:
                extra["calculation_receipt"] = ref
            else:
                ok, message = False, "缺少当前任务已持久化的计算回执"
        return json.dumps(
            {"ok": ok, "plan_id": public, "status": plan.status,
             "summary": ports.get("summary") if ok else None, "message": message, **extra},
            ensure_ascii=False,
        )
