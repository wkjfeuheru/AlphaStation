"""Transactional transcript capture and a row-fenced filesystem projection."""
import os
import logging
from datetime import timedelta
from uuid import UUID
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from .models.memory_generation import SessionLogStream, SessionLogEntry
from finance_multiagent.harness.runtime.session_logs import sanitize, encode
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require


def enabled():
    return os.getenv("FMA_SESSION_LOG_ENABLED", "0") == "1"


def append(session, *, workspace, stream, event_id, kind, payload, actor=None, plan_id=None, turn_id=None):
    session.execute(insert(SessionLogStream).values(id=stream, workspace_id=workspace, seq=0,
        archived_seq=0, parts=[], updated_at=now()).on_conflict_do_nothing())
    row = session.get(SessionLogStream, stream, with_for_update=True, populate_existing=True)
    require(row.workspace_id == workspace, "permission_denied", "日志工作区不一致")
    prior = session.get(SessionLogEntry, event_id)
    if prior:
        require(prior.stream_id == stream and prior.body['type'] == kind and prior.body['payload'] == sanitize(payload),
                "idempotency_conflict", "日志事件内容不可变更")
        require(all(prior.body.get(key) == (str(value) if value else None)
                    for key,value in [('actor_id',actor),('plan_id',plan_id),('turn_id',turn_id)]),
                'idempotency_conflict', '日志事件归属不可变更')
        return prior
    row.seq += 1
    row.updated_at = now()
    body = {"schema_version": 1, "event_id": str(event_id), "seq": row.seq, "timestamp": now().isoformat(),
            "workspace_id": str(workspace), "session_id": str(stream), "actor_id": str(actor) if actor else None,
            "plan_id": str(plan_id) if plan_id else None, "turn_id": str(turn_id) if turn_id else None,
            "type": kind, "payload": sanitize(payload)}
    entry = SessionLogEntry(id=event_id, stream_id=stream, seq=row.seq, body=body)
    session.add(entry)
    session.flush()
    return entry


def capture(session, *, workspace, stream, event_id, kind, fields, turn_id=None, plan_id=None):
    if not enabled():
        return
    from .models.models import Turn, Plan, Workspace
    from finance_multiagent.shared.ids import decode_id
    payload = dict(fields)
    payload.update(payload.pop('_log', {}) or {})
    if not plan_id and fields.get('plan_id'):
        plan_id = decode_id('pl', fields['plan_id'])
    actor = None
    turn = session.get(Turn, turn_id) if turn_id else None
    if turn:
        actor = UUID(turn.input_json['initiator_id']) if turn.input_json.get('initiator_id') else None
        if kind == 'turn.queued':
            payload['user_input'] = turn.input_json
        if kind == 'turn.completed':
            payload['answer'] = turn.answer_json
    plan = session.get(Plan, plan_id) if plan_id else None
    if plan:
        actor = UUID(plan.root_spec['initiator_id']) if (plan.root_spec or {}).get('initiator_id') else actor
        if kind == 'plan.created':
            payload['user_input'] = plan.inputs
        if kind == 'supplement.received':
            from .models.planning import Supplement
            supplement = session.get(Supplement, UUID(payload['supplement_id']))
            require(supplement and supplement.plan_id == plan.id, 'log_corrupt', '补充消息不存在')
            payload['user_input'] = {'content':supplement.content,'file_refs':supplement.file_refs}
            actor = supplement.user_id
        if kind in {'plan.succeeded', 'plan.failed', 'plan.cancelled'}:
            from .models.execution import PlanRun
            run = session.get(PlanRun, plan.current_plan_run_id) if plan.current_plan_run_id else None
            payload['result'] = run.output_ports if run else None
            payload['run_id'] = str(run.id) if run else None
    actor = actor or session.get(Workspace, workspace).owner_id
    return append(session, workspace=workspace, stream=stream, event_id=event_id, kind=kind,
                  payload=payload, actor=actor, plan_id=plan_id, turn_id=turn_id)


def entries(session, stream, after=0, through=None):
    query = select(SessionLogEntry).where(SessionLogEntry.stream_id == stream, SessionLogEntry.seq > after)
    if through is not None:
        query = query.where(SessionLogEntry.seq <= through)
    return [row.body for row in session.scalars(query.order_by(SessionLogEntry.seq))]


def archive_one(factory, store):
    # This dedicated row lock is held across a bounded local write, never a model or business call.
    # No expired worker can publish a manifest while a new writer owns this stream.
    with factory() as session:
        row = session.scalar(select(SessionLogStream).where(SessionLogStream.archived_seq < SessionLogStream.seq,
            or_(SessionLogStream.retry_after.is_(None), SessionLogStream.retry_after <= now()))
            .order_by(SessionLogStream.updated_at).limit(1).with_for_update(skip_locked=True))
        if row is None:
            return False
        values = entries(session, row.id, row.archived_seq, min(row.seq, row.archived_seq + 64))
        bounded, size = [], 0
        for value in values:
            length = len(encode(value)) + 1
            if bounded and size + length > 256000:
                break
            bounded.append(value)
            size += length
        try:
            part = store.write(str(row.workspace_id), str(row.id), bounded)
            parts = [*row.parts, part]
            store.manifest(str(row.workspace_id), str(row.id), parts)
        except Exception as error:
            row.error = getattr(error,'code',type(error).__name__)
            row.retry_after = now()+timedelta(seconds=30)
            logging.getLogger(__name__).warning('Transcript archive %s failed (%s)',row.id,row.error)
            session.commit()
            return False
        row.parts, row.archived_seq, row.error = parts, part['last'], None
        row.retry_after = None
        session.commit()
    return True


def read(session, store, stream, through=None):
    row = session.get(SessionLogStream, stream)
    require(row is not None, "not_found", "日志不存在")
    end = row.seq if through is None else through
    require(row.archived_seq >= end, "log_pending", "日志尚未完整归档")
    result = []
    for part in row.parts:
        if part['first'] > end:
            break
        result.extend(e for e in store.read(str(row.workspace_id), str(stream), part) if e['seq'] <= end)
    require([e['seq'] for e in result] == list(range(1, end + 1)), "log_corrupt", "日志范围不完整")
    return result
