import json
import logging
import os
import re
import socket
import time

from sqlalchemy import func, select

log = logging.getLogger(__name__)

from finance_multiagent.application.runtime import require_tier
from finance_multiagent.agents.prompts import assemble
from finance_multiagent.agents.prompts import freeze_baseline
from finance_multiagent.harness.runtime.launcher import TurnCancelled
from finance_multiagent.application.runtime import run_agent
from finance_multiagent.harness.capabilities.telemetry.service import EMIT
from finance_multiagent.harness.capabilities.telemetry.service import SCOPE
from finance_multiagent.shared.serialization import iso
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.infrastructure.events.streams import append_event
from finance_multiagent.infrastructure.events.streams import lock_thread
from finance_multiagent.infrastructure.events.streams import publish_thread
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.finance import calculation as pure_calculation
from finance_multiagent.application.conversations import queue as turn_queue
from finance_multiagent.application.operations.model_budget import ModelBudget
from finance_multiagent.shared.clock import now
from finance_multiagent.application.operations.release import permit_work
from finance_multiagent.application.research.tools import _direct_result
from finance_multiagent.application.research.tools import admit_turn
from finance_multiagent.application.research.tools import discovery
from finance_multiagent.application.research.tools import make_calculator_tool
from finance_multiagent.application.research.tools import recovered_plans
from finance_multiagent.application.research.tools import routed_research_tool


def skill_cards(session):
    from finance_multiagent.infrastructure.persistence.models.orchestration import Bundle
    from finance_multiagent.infrastructure.persistence.models.orchestration import Skill

    rows = session.execute(select(Skill.name, Bundle.version).outerjoin(
        Bundle, Bundle.id == Skill.current_bundle_id).where(Skill.status == "enabled").order_by(Skill.name))
    return [{"name": name, "version": version} for name, version in rows]


def _tool_event(session, turn, kind, fields):
    lock_thread(session, turn.thread_id)
    return append_event(
        session,
        workspace_id=turn.workspace_id,
        thread_id=turn.thread_id,
        turn_id=turn.id,
        event_type=kind,
        fields=fields,
    )


def _history_dependencies(session, turn, through_seq):
    previous_turns = select(Turn.id).where(Turn.thread_id == turn.thread_id,
        Turn.workspace_id == turn.workspace_id, Turn.seq <= through_seq)
    thread_plans = select(Plan.id).where(Plan.workspace_id == turn.workspace_id,
                                       Plan.origin_thread_id == turn.thread_id)
    refs = [encode_id("prv", ident) for ident in session.scalars(select(ProvenanceRecord.id).where(
        ProvenanceRecord.workspace_id == turn.workspace_id,
        (ProvenanceRecord.turn_id.in_(previous_turns)) | (ProvenanceRecord.plan_id.in_(thread_plans))))]
    from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
    from sqlalchemy import cast, String
    prior_ids = select(cast(Turn.id, String)).where(Turn.thread_id == turn.thread_id,
                     Turn.workspace_id == turn.workspace_id, Turn.seq <= through_seq)
    refs.extend(ref for call in session.scalars(select(WorkspaceToolCall).where(
        WorkspaceToolCall.workspace_id == turn.workspace_id,
        WorkspaceToolCall.state["turn_id"].astext.in_(prior_ids))) for ref in call.state.get("receipts", []))
    return sorted(set(refs))


def committed_history(session, turn, read_checkpoint):
    """Seed from the latest readable committed checkpoint, then replay visible answers in order."""
    from finance_multiagent.application.provenance.evidence import redact_result

    prior = select(Turn).where(Turn.thread_id == turn.thread_id, Turn.workspace_id == turn.workspace_id,
                              Turn.seq < turn.seq, Turn.status == "succeeded")
    history, watermark = [], 0
    for previous in session.scalars(prior.where(Turn.checkpoint_id.is_not(None)).order_by(Turn.seq.desc())):
        parent = f"chat:{turn.thread_id}"
        if previous.lease_token:
            parent += f":{previous.lease_token}"
        state = read_checkpoint({"configurable":{"thread_id":parent, "checkpoint_id":previous.checkpoint_id}})
        if state and "messages" in state.get("channel_values", {}):
            # Check dependency receipts as well as explicit citations: summaries can
            # paraphrase a source without retaining its ID in the checkpoint text.
            refs = _history_dependencies(session, turn, previous.seq)
            transcript = {"messages": [m.model_dump(mode="json") if hasattr(m, "model_dump") else m
                                      for m in state["channel_values"]["messages"]]}
            visible = redact_result(session, transcript, dependencies=refs, workspace=turn.workspace_id)
            if "messages" not in visible:
                continue
            history = list(state["channel_values"]["messages"])
            watermark = previous.seq
            break
    for completed in session.scalars(prior.where(Turn.seq > watermark).order_by(Turn.seq)):
        question = (completed.input_json or {}).get("content")
        answer = completed.answer_json or {}
        content = answer.get("content")
        if not isinstance(question,str) or not isinstance(content,str):
            continue
        # A later turn can paraphrase any earlier answer without fetching a new
        # source. Rebuilding from visible answers must retain that ancestry too.
        dependencies = _history_dependencies(session, turn, completed.seq)
        # Earlier shortcut turns stored the link only in the final line.
        summary, marker, suffix = content.rpartition("\n\n研究记录：")
        public = answer.get("research_plan_id") or (suffix if marker else None)
        if isinstance(public, str) and re.fullmatch(r"pl_[a-f0-9]{32}", public):
            replay = "研究记录：" + public
            plan = session.get(Plan, decode_id("pl", public))
            if plan and plan.workspace_id == turn.workspace_id and plan.origin_thread_id == turn.thread_id:
                refs = [encode_id("prv", ident) for ident in session.scalars(select(ProvenanceRecord.id)
                        .where(ProvenanceRecord.plan_id == plan.id))]
                visible = redact_result(session, answer, dependencies=dependencies + refs, workspace=turn.workspace_id)
                if "content" in visible:
                    replay = (summary if marker else content)[:3900] + "\n" + replay
        else:
            visible = redact_result(session, answer, dependencies=dependencies, workspace=turn.workspace_id)
            replay = (visible.get("content") or "此前答复的来源当前不可用")[:4000]
        history.extend([{"role":"user", "content":question[:2000]}, {"role":"assistant", "content":replay}])
    return history


def turn_tools(turn, token, should_stop, receipts):
    """Assemble the exact callable set used by the chat engine, including scheduled turns."""
    from finance_multiagent.application.automations.tools import draft_tool
    from finance_multiagent.application.research.memory import leader_tools as memory_tools
    from finance_multiagent.application.workspaces.tool_files import leader_tools as file_tools
    from finance_multiagent.application.workspaces.tools import for_turn

    tools = [routed_research_tool(turn, should_stop),
             make_calculator_tool(turn, should_stop, recovered=receipts)]
    if not (turn.input_json or {}).get("scheduled_run_id"):
        tools.append(draft_tool(turn, token))
    return [*tools, discovery(turn.skill_binding), *memory_tools(turn), *file_tools(turn),
            *for_turn(turn, token, stop=should_stop)]


def execute_turn(session, turn_id, token):
    turn = session.get(Turn, turn_id)
    if not turn_queue.owns(turn, token):
        return
    hold = os.getenv("FMA_TURN_HOLD_SECONDS", "").strip()
    if hold:
        time.sleep(float(hold))
    thread_id = turn.thread_id

    def should_stop():
        if turn.started_at and (now()-turn.started_at).total_seconds() >= 1800:
            raise DomainError("upstream_timeout", "研究回合超过三十分钟时限")
        with session_factory()() as db:
            return turn_queue.check_lease(db, turn.id, token)

    def read_steers():
        with session_factory()() as db:
            return turn_queue.take_steers(db, turn, token)

    def run_model(**kwargs):
        # Batch nearby chunks so fencing the live stream costs at most one
        # short transaction per 50 ms while delivering the first token immediately.
        buffer = []
        sent = 0
        last = 0.0

        def flush():
            nonlocal sent, last
            if buffer:
                _token(turn, "".join(buffer), sent, token)
                buffer.clear()
                sent += 1
                last = time.monotonic()

        def on_token(delta, index):
            buffer.append(delta)
            if time.monotonic() - last >= 0.05:
                flush()

        # Never stream the internal completion declaration into the chat.
        result = run_agent(on_token=(lambda *_: None) if kwargs.get("output_schema") else on_token, **kwargs)
        flush()
        return result

    try:
        if should_stop():
            raise TurnCancelled()
        content = (turn.input_json or {}).get("content") or ""
        attachments = (turn.input_json or {}).get("attachments") or []
        from finance_multiagent.application.research.routing import simple_request
        raw = turn.input_json or {}
        scheduled = bool(raw.get("scheduled_run_id"))
        from finance_multiagent.application.automations.objectives import INSTRUCTIONS, ScheduledAnswer
        goals = {}
        if scheduled:
            from finance_multiagent.infrastructure.persistence.models.automation import ScheduledRun
            snapshot = session.scalar(select(ScheduledRun.outcome_json).where(
                ScheduledRun.turn_id == turn.id, ScheduledRun.workspace_id == turn.workspace_id,
                ScheduledRun.thread_id == turn.thread_id))
            goals = (snapshot or {}).get("goals", {})
        # Preserve the original admission path for pre-upgrade turns without frozen goals.
        required = set(goals.get("required", []))
        automatic_research = "ptc" in required or (
            "data" in required and bool(goals["symbols"] or goals["metrics"]))
        if automatic_research or raw.get('requested_mode') or (not attachments and simple_request(content.strip())):
            accepted = (admit_turn(turn, tool_execution="ptc")
                        if "ptc" in required and not raw.get("requested_mode") else admit_turn(turn))
            answer = accepted['reason']
            if accepted.get('execution_mode') == 'direct':
                result = json.loads(_direct_result(accepted['plan_id'], should_stop, wait_seconds=8))
                answer = result.get('summary') or result.get('message') or answer
            if _succeed(session, turn, f"{answer}\n\n研究记录：{accepted['plan_id']}", {}, None, token,
                        research_plan_id=accepted["plan_id"]):
                return
        require_tier("standard")
        untrusted = []
        receipts, existing_plans = recovered_plans(session, turn, should_stop)
        if existing_plans:
            content += "\n该回合在实例接管前已创建下列计划。请沿用这些结果，避免重复提交相同研究。"
            untrusted.append(("prior_plan_results", json.dumps(existing_plans, ensure_ascii=False)))
        if attachments:
            untrusted.append(("attachments", json.dumps(attachments, ensure_ascii=False)))
            content += "\n附件沿用原 file_id 与 sha256，使用 read(ref=file_id) 按绑定读取。"
        if turn.skill_binding:
            content += "\n本回合选定技能：" + json.dumps(turn.skill_binding, ensure_ascii=False)
        from finance_multiagent.infrastructure.persistence.models.models import Workspace
        workspace = session.get(Workspace, turn.workspace_id)
        cards = skill_cards(session)
        baseline_hash, baseline = freeze_baseline(
            workspace={"name": None if workspace is None else workspace.name},
            skill_cards=cards,
            agent_md="",
        )
        tools = turn_tools(turn, token, should_stop, receipts)
        schema = json.dumps([{"name": item.name, "description": item.description} for item in tools], ensure_ascii=False)
        prompt, _layers = assemble(
            profile="leader",
            role_mode="turn",
            tools_schema=schema,
            baseline_payload=baseline,
            untrusted=untrusted,
        )
        budget = ModelBudget(turn.workspace_id, "main", turn_id=turn.id)

        def emit_tool(kind, fields):
            with session_factory()() as s:
                turn_queue.guard_write(s, turn, token)
                payload = _tool_event(s, turn, kind, fields)
                s.commit()
                publish_thread(turn.thread_id, kind, payload, persistent=True)

        from finance_multiagent.harness.capabilities.context.history import on_compacted

        compact_tok = on_compacted.set(
            lambda fields: emit_tool("context.compacted", {**fields, "baseline_hash": baseline_hash})
        )
        emit_tok = EMIT.set(emit_tool)
        scope_tok = SCOPE.set({"turn_id": turn.id, "agent": "leader"})
        try:
            from finance_multiagent.application.runtime import checkpointer
            history = committed_history(session, turn, lambda config: checkpointer().get(config))
            total = {"prompt_tokens": 0, "completion_tokens": 0}
            while True:
                answer, usage, checkpoint = run_model(
                    mode="turn", tools=tools, checkpoint_thread=f"chat:{thread_id}:{token}",
                    user_text=content, history=history, should_stop=should_stop, budget=budget,
                    prompt=prompt + INSTRUCTIONS if scheduled else prompt,
                    **({"output_schema": ScheduledAnswer} if scheduled else {}),
                    read_steers=read_steers,
                )
                for key in total:
                    total[key] += usage.get(key, 0)
                declaration = ScheduledAnswer.model_validate_json(answer) if scheduled else None
                if _succeed(session, turn, declaration.answer if declaration else answer, total, checkpoint, token,
                            declaration=declaration):
                    break
                # A steer arrived during the last model request. Its content enters
                # the existing checkpoint through before_model on the next pass.
                content, history = None, []
        finally:
            EMIT.reset(emit_tok)
            SCOPE.reset(scope_tok)
            on_compacted.reset(compact_tok)
    except turn_queue.LeaseLost:
        return
    except TurnCancelled:
        _terminal(session, turn, "cancelled", "用户取消", "cancelled", token)
    except DomainError as error:
        _terminal(session, turn, "failed", error.message, error.code, token)
    except Exception:
        log.exception("turn.execute failed turn_id=%s", turn.id)
        _terminal(session, turn, "failed", "本次没有完成", "internal_error", token)


def requeue_stale(session, queue):
    if not permit_work(session):
        return
    # A committed receipt survives a process stop between HTTP acceptance and Redis delivery.
    queued = session.scalars(select(Turn.id).where(
        Turn.status == "queued", turn_queue.head_of_queue()
    ).order_by(Turn.created_at).limit(32)).all()
    for turn_id in queued:
        if queue.set(f"turn:redispatch:{turn_id}", "1", nx=True, ex=15):
            queue.xadd("turn:run", {"turn_id": str(turn_id)}, maxlen=10000)
    cutoff = now() - turn_queue.LEASE
    stale = session.execute(select(Turn.id, Turn.thread_id).where(
        Turn.status == "running", func.coalesce(Turn.heartbeat_at, Turn.started_at, Turn.created_at) <= cutoff,
    ).order_by(Turn.created_at).limit(32)).all()
    session.commit()
    for turn_id, thread_id in stale:
        turn = _lock_turn(session, thread_id, turn_id)
        if turn is None or turn.status != "running" or (turn.heartbeat_at or turn.started_at or turn.created_at) > cutoff:
            session.rollback()
            continue
        turn.status = "queued"
        turn.lease_token = None
        turn.heartbeat_at = None
        fields = {"thread_id": encode_id("th", turn.thread_id), "status": "queued"}
        append_event(session, workspace_id=turn.workspace_id, thread_id=turn.thread_id, turn_id=turn.id,
                     event_type="turn.queued", fields=fields)
        session.commit()
        queue.xadd("turn:run", {"turn_id": str(turn.id)}, maxlen=10000)


def claim_turn(session, turn_id, token):
    if not permit_work(session):
        return None
    thread_id = session.scalar(select(Turn.thread_id).where(Turn.id == turn_id))
    if thread_id is None:
        session.rollback()
        return None
    turn = _lock_turn(session, thread_id, turn_id)
    if turn is None or turn.status != "queued":
        session.rollback()
        return None
    if not turn_queue.has_capacity(session, turn.id):
        session.rollback()
        return None
    turn.lease_token = token
    stamp = now()
    turn.status = "running"
    turn.started_at = stamp
    turn.heartbeat_at = stamp
    payload = append_event(session, workspace_id=turn.workspace_id, thread_id=turn.thread_id, turn_id=turn.id,
                           event_type="turn.started", fields={"thread_id": encode_id("th", turn.thread_id), "status": "running",
                                                        "worker": socket.gethostname()})
    session.commit()
    publish_thread(thread_id, "turn.started", payload, persistent=True)
    return turn.id


def _succeed(session, turn, answer, usage, checkpoint, token, *, research_plan_id=None, declaration=None):
    locked = _lock_turn(session, turn.thread_id, turn.id)
    if not turn_queue.owns(locked, token):
        session.rollback()
        return True
    if any(x.get("attempt") != str(token) for x in locked.steers):
        session.rollback()
        return False
    if declaration:
        from uuid import UUID
        from finance_multiagent.infrastructure.persistence.models.automation import ScheduledRun
        run = session.scalar(select(ScheduledRun).where(
            ScheduledRun.id == UUID(locked.input_json["scheduled_run_id"]), ScheduledRun.turn_id == locked.id,
            ScheduledRun.workspace_id == locked.workspace_id, ScheduledRun.thread_id == locked.thread_id))
        if run is None:
            raise DomainError("contract_violation", "定时任务缺少关联执行记录")
        run.outcome_json = {**(run.outcome_json or {}), "declaration": declaration.model_dump(exclude={"answer"})}
    citations = _citations(session, locked.id)
    receipts = _calculation_receipts(session, locked)
    plans_failed = _failed_plan(session, locked.id)
    locked.status = "succeeded"
    locked.ended_at = now()
    locked.checkpoint_id = checkpoint
    locked.usage_json = usage
    locked.answer_json = {
        "content": answer, "citations": citations,
        **({"research_plan_id": research_plan_id} if research_plan_id else {}),
        **({"calculation_receipt": receipts[-1], "calculation_receipts": receipts} if receipts else {}),
        "data_status": "failed" if plans_failed else ("ok" if citations else "none"),
    }
    payload = append_event(session, workspace_id=locked.workspace_id, thread_id=locked.thread_id, turn_id=locked.id,
                           event_type="turn.completed", fields={
                               "thread_id": encode_id("th", locked.thread_id), "status": "succeeded", "usage": usage,
                           })
    session.commit()
    publish_thread(locked.thread_id, "turn.completed", payload, persistent=True)
    _live(locked, "agent.completed", {"turn_id": encode_id("tu", locked.id), "answer": answer, "usage": usage, "ts": iso(now())})
    return True


def _terminal(session, turn, status, message, code, token=None):
    locked = _lock_turn(session, turn.thread_id, turn.id)
    if not turn_queue.owns(locked, token):
        session.rollback()
        return
    locked.status = status
    locked.error = message
    locked.ended_at = now()
    event = "turn.cancelled" if status == "cancelled" else "turn.failed"
    fields = {"thread_id": encode_id("th", locked.thread_id), "status": status}
    if status == "failed":
        fields.update(error_code=code, message=message)
    payload = append_event(session, workspace_id=locked.workspace_id, thread_id=locked.thread_id, turn_id=locked.id,
                           event_type=event, fields=fields)
    session.commit()
    publish_thread(locked.thread_id, event, payload, persistent=True)


def _lock_turn(session, thread_id, turn_id):
    lock_thread(session, thread_id)
    return session.get(Turn, turn_id, with_for_update=True, populate_existing=True)


def _citations(session, turn_id):
    rows = session.scalars(select(ProvenanceRecord).where(
        ProvenanceRecord.turn_id == turn_id, ProvenanceRecord.status == "ok")).all()
    return [{
        "kind": "document" if row.locator and "doc_id=" in row.locator else "data", "source": row.source, "tool": row.tool,
        "locator": row.locator or row.tool, "quote": row.snippet, "confidence": "medium",
        "provenance_id": encode_id("prv", row.id), "as_of": iso(row.as_of), "fetched_at": iso(row.fetched_at),
        "result_hash": row.result_hash, "pit_quality": row.pit_quality, "warnings": row.warnings or [],
    } for row in rows]


def _calculation_receipts(session, turn):
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import Task
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent

    rows = session.scalars(select(TaskRun.output_ports).select_from(Plan)
        .join(PlanEvent, PlanEvent.plan_id == Plan.id)
        .join(Task, Task.plan_id == Plan.id)
        .join(TaskRun, TaskRun.id == Task.current_task_run_id)
        .where(PlanEvent.type == "plan.created",
               PlanEvent.payload["origin_turn_id"].astext == encode_id("tu", turn.id),
               Plan.workspace_id == turn.workspace_id, Plan.origin_thread_id == turn.thread_id,
               Plan.inputs["direct_mode"].astext == pure_calculation.MODE,
               Plan.status == "succeeded", TaskRun.status == "succeeded")
        .order_by(Plan.created_at, Plan.id))
    refs = [ref for ports in rows if (ref := pure_calculation.receipt_reference(ports))]
    from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
    root_rows = session.scalars(select(PlanRun.output_ports).select_from(Plan)
        .join(PlanEvent, PlanEvent.plan_id == Plan.id)
        .join(PlanRun, PlanRun.id == Plan.current_plan_run_id)
        .where(PlanEvent.type == 'plan.created',
            PlanEvent.payload['origin_turn_id'].astext == encode_id('tu', turn.id),
            Plan.workspace_id == turn.workspace_id, Plan.origin_thread_id == turn.thread_id,
            Plan.inputs['direct_mode'].astext == pure_calculation.MODE,
            Plan.execution_status == 'SUCCEEDED', PlanRun.status == 'succeeded'))
    refs.extend(ref for ports in root_rows if (ref := pure_calculation.receipt_reference(ports)))
    return list({(ref['artifact_id'], ref['version'], ref['content_hash']): ref for ref in refs}.values())


def _failed_plan(session, turn_id):
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.orchestration import PlanEvent
    return session.scalar(select(Plan.id).join(PlanEvent,PlanEvent.plan_id==Plan.id).where(
        PlanEvent.type=="plan.created",PlanEvent.payload["origin_turn_id"].astext==encode_id("tu",turn_id),
        Plan.status=="failed", Plan.inputs["direct_mode"].astext.is_distinct_from(pure_calculation.MODE)).limit(1)) is not None


def _token(turn, delta, index, token):
    with session_factory()() as db:
        turn_queue.guard_write(db, turn, token)
        _live(turn, "agent.token", {"turn_id": encode_id("tu", turn.id), "delta": delta, "index": index, "ts": iso(now())})


def _live(turn, event_type, payload):
    publish_thread(turn.thread_id, event_type, payload, persistent=False)
