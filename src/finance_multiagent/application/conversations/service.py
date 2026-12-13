from finance_multiagent.infrastructure.events.tracing import carrier
import os
from datetime import timedelta

from sqlalchemy import String, cast, func, select, update
from sqlalchemy.exc import IntegrityError

from finance_multiagent.shared.serialization import iso
from finance_multiagent.infrastructure.persistence.models.models import ApiIdempotency
from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.persistence.models.models import TurnEvent
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.infrastructure.events.streams import append_event
from finance_multiagent.infrastructure.events.streams import publish_thread
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.application.operations.audit import record
from finance_multiagent.shared.clock import now
from finance_multiagent.application.operations.release import require_admission
from finance_multiagent.application.conversations.threads import _thread
from finance_multiagent.application.conversations.rules import bind_attachments
from finance_multiagent.application.conversations.rules import idempotency_identity
from finance_multiagent.application.conversations.rules import request_fingerprint


class Accepted:
    def __init__(self, body, replay=False):
        self.body = body
        self.replay = replay


def concurrency_limit():
    raw = os.getenv("FMA_MAX_CONCURRENT_TURNS", "8")
    try:
        return max(1, int(raw))
    except ValueError:
        return 8


def submit_message(session, thread_id, payload, header_key, request_id, *, background=None):
    user = current_user(session)
    content = payload.get("content")
    if not isinstance(content, str) or not content.strip() or len(content) > 20000:
        raise DomainError("invalid_argument", "消息长度需为 1–20000 个字符")
    skill_refs = payload.get("skill_refs") or []
    key = idempotency_identity(header_key, payload.get("client_msg_id"))
    fingerprint = request_fingerprint(content, payload.get("attachments") or [], skill_refs)
    requested, constraints = payload.get('requested_mode'), payload.get('constraints')
    if requested is not None or constraints is not None:
        from finance_multiagent.application.research.routing import MODES
        from finance_multiagent.shared.errors import require
        from finance_multiagent.shared.serialization import digest
        require(requested is None or isinstance(requested, str) and requested in MODES,
                'execution_mode_invalid', '请选择有效执行模式')
        require(constraints is None or isinstance(constraints, dict), 'invalid_argument', '研究约束必须为对象')
        fingerprint = digest({'message': fingerprint, 'requested_mode': requested, 'constraints': constraints}).removeprefix('sha256:')
    thread = _thread(session, user, thread_id, for_update=True)
    if thread.status != "active":
        raise DomainError("forbidden", "已归档线程不能发送消息")
    workspace = session.get(Workspace, thread.workspace_id)
    if workspace is None or workspace.status != "active":
        raise DomainError("forbidden", "已归档工作区不能发送消息")
    path = "/api/v1/threads/" + thread_id + "/messages"
    replay = _replay_if_exists(session, user, path, key, fingerprint)
    if replay is not None:
        return replay
    try:
        turn, event, body = _stage_turn(session, thread, workspace, user, payload, path, key, fingerprint, request_id)
        session.commit()
    except IntegrityError as error:
        session.rollback()
        return _integrity(session, error, user, path, key, fingerprint)
    if background is None:
        dispatch_turn(thread.id, event, turn.id)
    else:
        background.add_task(dispatch_turn, thread.id, event, turn.id)
    return Accepted(body)


def stage_first_turn(session, thread, content, run_id, request_id):
    """Stage the same durable turn and audit trail as interactive submission."""
    user = current_user(session)
    workspace = session.get(Workspace, thread.workspace_id)
    path = "/api/v1/threads/" + encode_id("th", thread.id) + "/messages"
    turn, event, _ = _stage_turn(session, thread, workspace, user, {"content": content}, path,
                                  f"schedule-{run_id}", request_fingerprint(content, [], []),
                                  request_id, scheduled_run_id=run_id)
    return turn, event


def _stage_turn(session, thread, workspace, user, payload, path, key, fingerprint, request_id,
                *, scheduled_run_id=None):
    thread_id = encode_id("th", thread.id)
    require_admission(session)
    content, skill_refs = payload["content"], payload.get("skill_refs")
    requested, constraints = payload.get("requested_mode"), payload.get("constraints")
    last_seq = session.scalar(select(func.max(Turn.seq)).where(Turn.thread_id == thread.id))
    from finance_multiagent.application.research.skill_bundles import selection
    binding = selection(session, skill_refs)
    attachments = _attachments(session, thread.workspace_id, payload.get("attachments") or [])
    stamp = now()
    seq = int(last_seq or 0) + 1
    turn = Turn(
        id=new_uuid(), workspace_id=thread.workspace_id, thread_id=thread.id, seq=seq, status="queued",
        input_json={"trace_context":carrier(), "kind": "text", "content": content, "attachments": attachments, "client_msg_id": payload.get("client_msg_id"),
                    'initiator_id': str(user.id),
                    **({"scheduled_run_id": str(scheduled_run_id)} if scheduled_run_id else {}),
                    **({'requested_mode': requested} if requested is not None else {}),
                    **({'constraints': constraints} if constraints is not None else {})},
        requested_skill_refs=skill_refs or None, skill_binding=binding, idempotency_key=key, created_at=stamp,
    )
    session.add(turn)
    if not thread.title:
        thread.title = content.strip().replace("\n", " ")[:40]
    thread.last_turn_at = stamp
    thread.updated_at = stamp
    # Touch the shared workspace only once the independent thread writes are ready.
    event = append_event(session, workspace_id=thread.workspace_id, thread_id=thread.id, turn_id=turn.id,
                         event_type="turn.queued", fields={"thread_id": thread_id, "status": "queued"})
    body = {"turn_id": encode_id("tu", turn.id), "thread_id": thread_id, "status": "queued",
            "seq": seq, "resolved_skill_binding": binding}
    session.add(ApiIdempotency(
        id=new_uuid(), actor_id=encode_id("us", user.id), path=path, key=key, request_hash=fingerprint,
        response_status=202, response_json=body, expires_at=stamp + timedelta(hours=24),
    ))
    record(session, workspace_id=thread.workspace_id, actor=user, action="turn.submit", target_type="turn",
           target_id=turn.id, detail={"seq": seq}, request_id=request_id)
    touched = session.execute(update(Workspace).where(
        Workspace.id == workspace.id, Workspace.status == "active",
    ).values(last_activity_at=func.greatest(Workspace.last_activity_at, stamp),
             updated_at=func.greatest(Workspace.updated_at, stamp))
      .execution_options(synchronize_session=False))
    if not touched.rowcount:
        raise DomainError("forbidden", "已归档工作区不能发送消息")
    return turn, event, body


def public_steer(item):
    return {key: item[key] for key in ("turn_id", "steer_id", "content", "status")}


def steer_turn(session, thread_id, payload, header_key, request_id):
    from finance_multiagent.infrastructure.persistence.idempotency import find_receipt
    from finance_multiagent.infrastructure.persistence.idempotency import save_receipt
    user = current_user(session)
    if payload.get('plan_id'):
        from finance_multiagent.application.research import controls as research_controls
        from finance_multiagent.application.research import root_state as root_execution
        from finance_multiagent.shared.errors import require
        from finance_multiagent.shared.serialization import digest
        thread = _thread(session, user, thread_id)
        plan_id = parse_id('pl', payload['plan_id'], '研究不存在')
        from finance_multiagent.infrastructure.persistence.models.models import Plan
        candidate = session.get(Plan, plan_id)
        require(candidate and candidate.origin_thread_id == thread.id and candidate.workspace_id == thread.workspace_id,
                'not_found', '研究不存在')
        key = idempotency_identity(header_key, payload.get('client_msg_id'))
        actor, path = encode_id('us', user.id), f'/api/v1/threads/{thread_id}/steer'
        fingerprint = digest(payload).removeprefix('sha256:')
        prior = find_receipt(session, actor, path, key, fingerprint, durable=True)
        if prior:
            return Accepted(prior.response_json, replay=True)
        plan = root_execution.locked(session, plan_id)
        body = research_controls.submit_supplement(session, plan, user, payload)
        body['plan_id'] = payload['plan_id']
        save_receipt(session, actor, path, key, fingerprint, 202, body, durable=True)
        session.commit()
        return Accepted(body)
    thread = _thread(session, user, thread_id, for_update=True)
    content, public = payload.get("content"), payload.get("turn_id")
    if not isinstance(content, str) or not content.strip() or len(content) > 20000 or not isinstance(public, str):
        raise DomainError("invalid_argument", "需要目标 turn_id 和 1–20000 字补充内容")
    key = idempotency_identity(header_key, payload.get("client_msg_id"))
    actor, path = encode_id("us", user.id), f"/api/v1/threads/{thread_id}/steer"
    fingerprint = request_fingerprint(content, [public], [])
    previous = find_receipt(session, actor, path, key, fingerprint, durable=True)
    turn = session.get(Turn, parse_id("tu", public, "turn 不存在"), with_for_update=True)
    if turn is None or turn.thread_id != thread.id:
        raise DomainError("not_found", "turn 不存在")
    if previous is not None:
        ident = previous.response_json["steer_id"]
        return Accepted(next(public_steer(x) for x in turn.steers if x["steer_id"] == ident), replay=True)
    if turn.status != "running":
        raise DomainError("turn_not_running", "目标回合已结束或尚未开始，可作为新消息发送", {"status":turn.status})
    item = {"turn_id": public, "steer_id": str(new_uuid()), "content": content, "status": "received"}
    turn.steers = [*(turn.steers or []), item]
    event = append_event(session, workspace_id=turn.workspace_id, thread_id=thread.id, turn_id=turn.id,
                         event_type="turn.steer_received", fields=item)
    save_receipt(session, actor, path, key, fingerprint, 202, item, durable=True)
    record(session, workspace_id=thread.workspace_id, actor=user, action="turn.steer", target_type="turn",
           target_id=turn.id, detail={"steer_id": item["steer_id"]}, request_id=request_id)
    session.commit()
    publish_thread(thread.id, "turn.steer_received", event, persistent=True)
    return Accepted(item)


def cancel_turn(session, thread_id, turn_public, request_id):
    user = current_user(session)
    thread = _thread(session, user, thread_id, for_update=True)
    turn_id = parse_id("tu", turn_public, "turn 不存在")
    turn = session.scalar(
        select(Turn).where(Turn.id == turn_id, Turn.thread_id == thread.id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if turn is None or turn.thread_id != thread.id:
        raise DomainError("not_found", "turn 不存在")
    if turn.status not in {"queued", "running"}:
        raise DomainError("turn_not_running", "只能取消排队或运行中的 turn", {"status": turn.status})
    event = stage_cancellation(session, turn, request_id)
    session.commit()
    publish_thread(thread.id, "turn.cancelled", event, persistent=True)
    return turn_body(turn)


def stage_cancellation(session, turn, request_id):
    user = current_user(session)
    thread_id = encode_id("th", turn.thread_id)
    turn.status = "cancelled"
    turn.ended_at = now()
    turn.error = "用户取消"
    event = append_event(session, workspace_id=turn.workspace_id, thread_id=turn.thread_id, turn_id=turn.id,
                         event_type="turn.cancelled", fields={"thread_id": thread_id, "status": "cancelled"})
    record(session, workspace_id=turn.workspace_id, actor=user, action="turn.cancel", target_type="turn",
           target_id=turn.id, detail={}, request_id=request_id)
    return event


def list_turns(session, thread_id, status, cursor, limit):
    from finance_multiagent.shared.paging import decode_cursor
    from finance_multiagent.shared.paging import slice_page
    from finance_multiagent.shared.paging import typed
    from finance_multiagent.application.workspaces.service import _limit
    thread = _thread(session, current_user(session), thread_id)
    limit = _limit(limit)
    stmt = select(Turn).where(Turn.thread_id == thread.id)
    if status:
        stmt = stmt.where(Turn.status == status)
    if cursor:
        created, ident = decode_cursor(cursor, 2)
        stmt = stmt.where((Turn.created_at < typed(created, "dt")) | (
            (Turn.created_at == typed(created, "dt")) & (Turn.id < typed(ident, "uuid"))))
    rows = session.scalars(stmt.order_by(Turn.created_at.desc(), Turn.id.desc()).limit(limit + 1)).all()
    rows, next_cursor = slice_page(rows, limit, ("created_at", "id"))
    return [turn_body(row) for row in rows], next_cursor


def list_messages(session, thread_id, cursor, limit):
    from finance_multiagent.shared.paging import decode_cursor
    from finance_multiagent.shared.paging import encode_cursor
    from finance_multiagent.shared.paging import typed
    from finance_multiagent.application.workspaces.service import _limit

    thread = _thread(session, current_user(session), thread_id)
    limit = _limit(limit)
    turn_id = func.replace(cast(Turn.id, String), "-", "")
    user_created = func.date_trunc("second", Turn.created_at)
    user_message_id = func.concat("tu_", turn_id)
    assistant_created = func.date_trunc(
        "second", func.coalesce(Turn.ended_at, Turn.created_at)
    )
    assistant_message_id = func.concat("tu_", turn_id, ":assistant")
    tool_created = func.date_trunc("second", TurnEvent.created_at)
    tool_call = func.coalesce(
        func.nullif(TurnEvent.payload["tool_call_id"].astext, ""),
        func.replace(cast(TurnEvent.id, String), "-", ""),
    )
    tool_message_id = func.concat("tu_", turn_id, ":tool:", tool_call)

    def bounded(stmt, created, message_id):
        if cursor:
            created_text, ident = decode_cursor(cursor, 2)
            stamp = typed(created_text, "dt")
            stmt = stmt.where(
                (created < stamp)
                | ((created == stamp) & (message_id.collate("C") < ident))
            )
        return stmt.order_by(
            created.desc(), message_id.collate("C").desc()
        ).limit(limit + 1)

    user_stmt = bounded(
        select(Turn, user_created.label("created_at"), user_message_id.label("message_id"))
        .where(Turn.thread_id == thread.id),
        user_created,
        user_message_id,
    )
    assistant_stmt = bounded(
        select(Turn, assistant_created.label("created_at"), assistant_message_id.label("message_id"))
        .where(
            Turn.thread_id == thread.id,
            Turn.status.in_({"succeeded", "failed", "cancelled"}),
        ),
        assistant_created,
        assistant_message_id,
    )
    tool_stmt = bounded(
        select(
            TurnEvent,
            Turn,
            tool_created.label("created_at"),
            tool_message_id.label("message_id"),
        )
        .join(Turn, Turn.id == TurnEvent.turn_id)
        .where(Turn.thread_id == thread.id, TurnEvent.type == "tool.result"),
        tool_created,
        tool_message_id,
    )

    messages = []
    for turn, created, message_id in session.execute(user_stmt).all():
        messages.append(_user_message(turn, iso(created), message_id))
    for turn, created, message_id in session.execute(assistant_stmt).all():
        messages.append(_assistant_message(turn, iso(created), message_id))
    for event, turn, created, message_id in session.execute(tool_stmt).all():
        messages.append(_tool_message(turn, event, iso(created), message_id))
    messages.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
    page = messages[:limit]
    next_cursor = None
    if len(messages) > limit and page:
        last = page[-1]
        next_cursor = encode_cursor((last["created_at"], last["id"]))
    return page, next_cursor


def turn_body(row):
    return {
        "id": encode_id("tu", row.id), "thread_id": encode_id("th", row.thread_id), "seq": row.seq,
        "status": row.status, "steers": [public_steer(item) for item in row.steers or []], "input": row.input_json, "requested_skill_refs": row.requested_skill_refs,
        "skill_binding": row.skill_binding, "usage": row.usage_json, "error": row.error,
        "started_at": iso(row.started_at), "ended_at": iso(row.ended_at), "created_at": iso(row.created_at),
    }


def _attachments(session, workspace_id, requested):
    known = {}
    for public in sorted(requested):
        try:
            row = session.get(File, parse_id("file", public, "附件不存在"),with_for_update=True,populate_existing=True)
        except DomainError:
            row = None
        known[public] = {
            "workspace_id": encode_id("ws", workspace_id),
            "sha256": row.sha256 if row is not None else "",
            "active": bool(row is not None and row.removed_at is None and row.workspace_id == workspace_id),
        }
        if row is not None and known[public]["active"]:
            known[public]["name"] = row.name
    bound = bind_attachments(requested, known, encode_id("ws", workspace_id))
    for item in bound:
        item["name"] = known[item["file_id"]].get("name")
    return bound


def _user_message(turn, created, message_id):
    public = encode_id("tu", turn.id)
    return {
        "id": message_id or public, "thread_id": encode_id("th", turn.thread_id),
        "turn_id": public, "role": "user", "steers": [public_steer(x) for x in getattr(turn, "steers", []) or []],
        "content": (turn.input_json or {}).get("content") or "", "citations": [],
        "attachments": (turn.input_json or {}).get("attachments") or [],
        "status": turn.status, "created_at": created,
    }


def _tool_message(turn, event, created, message_id):
    public = encode_id("tu", turn.id)
    payload = event.payload or {}
    return {
        "id": message_id or public + ":tool:" + str(payload.get("tool_call_id") or event.id.hex),
        "thread_id": encode_id("th", turn.thread_id), "turn_id": public, "role": "tool",
        "content": payload.get("result_summary") or "", "citations": [
            {"kind": "provenance", "source": payload.get("tool"), "locator": item}
            for item in payload.get("provenance_ids") or []
        ],
        "attachments": [], "status": payload.get("status") or turn.status,
        "created_at": created,
    }


def _assistant_message(turn, created, message_id):
    public = encode_id("tu", turn.id)
    answer = turn.answer_json or {}
    text = answer.get("content") if turn.status == "succeeded" else (turn.error or "本次没有完成")
    return {
        "id": message_id or public + ":assistant",
        "thread_id": encode_id("th", turn.thread_id), "turn_id": public, "role": "assistant",
        "content": text or "", "citations": answer.get("citations") or [], "attachments": [],
        **({"calculation_receipts": answer["calculation_receipts"]} if answer.get("calculation_receipts") else {}),
        **({"calculation_receipt": answer["calculation_receipt"]} if answer.get("calculation_receipt") else {}),
        "status": turn.status, "data_status": answer.get("data_status"), "created_at": created,
    }


def _replay_if_exists(session, user, path, key, fingerprint):
    existing = session.scalar(select(ApiIdempotency).where(
        ApiIdempotency.actor_id == encode_id("us", user.id), ApiIdempotency.path == path, ApiIdempotency.key == key,
    ))
    if existing is not None:
        if existing.request_hash != fingerprint:
            raise DomainError("idempotency_conflict", "同一幂等键对应了不同的消息内容")
        return Accepted(existing.response_json, replay=True)
    return None


def _integrity(session, error, user, path, key, fingerprint):
    name = getattr(getattr(error.orig, "diag", None), "constraint_name", "") or ""

    replay = _replay_if_exists(session, user, path, key, fingerprint)
    if replay is not None:
        return replay
    if name == "uq_turns_idem":
        raise DomainError("idempotency_conflict", "同一消息已经受理")
    raise DomainError("conflict", "消息受理冲突")


def dispatch_turn(thread_id, event, turn_id):
    publish_thread(thread_id, "turn.queued", event, persistent=True)
    _enqueue(turn_id)


def _enqueue(turn_id):
    from finance_multiagent.infrastructure.cache.redis import redis_client
    try:
        with redis_client() as client:
            client.xadd("turn:run", {"turn_id": str(turn_id)}, maxlen=10000)
    except Exception:
        return
