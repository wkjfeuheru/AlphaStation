"""Workspace preferences and authorized semantic research memory."""

from datetime import timedelta
import os
from uuid import UUID

from sqlalchemy import select
from finance_multiagent.harness.capabilities.memory import keys, prompts
from finance_multiagent.harness.capabilities.memory.policy import _valid, _logical_id, _unexpired
from finance_multiagent.infrastructure.persistence import memory_commands as commands
from finance_multiagent.infrastructure.persistence.memory_commands import _current_heads

from finance_multiagent.infrastructure.storage import embedding
from finance_multiagent.infrastructure.storage.vectors import Vectors
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryHead
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryJob
from finance_multiagent.infrastructure.persistence.models.knowledge import StructuredMemory
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryTombstone
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.accounts.access import can_access_workspace
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require


def allowed_workspace(workspace):
    selected = {
        value.strip() for value in os.getenv("FMA_S5_EMBED_WORKSPACES", "").split(",") if value.strip()
    }
    return embedding.enabled() and str(workspace) in selected


def _workspace(session, ident, workspace):
    user = session.get(User, ident, populate_existing=True)
    ws = session.get(Workspace, workspace, populate_existing=True)
    return bool(
        user and user.status == "active" and ws and ws.status == "active" and can_access_workspace(user, ws)
    )


def delete_memory(session, actor, logical, *, expected):
    from finance_multiagent.infrastructure.persistence.memory_commands import delete_memory as delete

    delete(session, actor, logical, expected=expected, authorized=_workspace)
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryCandidate
    from sqlalchemy import update

    session.execute(
        update(MemoryCandidate)
        .where(
            MemoryCandidate.target_id == logical,
            MemoryCandidate.status.in_(["accepted", "published", "publishing"]),
        )
        .values(status="deleted")
    )


def preferences(session, workspace, actor, key=None):
    require(_workspace(session, actor, workspace), "permission_denied", "工作区不可访问")
    return [
        r
        for r in commands.preferences(session, workspace, key)
        if _generated_available(session, r.candidate_id, actor)
    ]


def write_preference(session, workspace, actor, key, value, source_event, *, expected, candidate_id=None):
    require(_workspace(session, actor, workspace), "permission_denied", "工作区不可访问")
    try:
        key = keys.canonical(key)
    except ValueError as error:
        raise DomainError("invalid_argument", "偏好键无效") from error
    require(
        isinstance(value.get("text"), str) and 0 < len(value["text"].strip()) <= 1500,
        "invalid_argument",
        "偏好必须是 1–1500 字的文本",
    )
    return commands.write_preference(
        session, workspace, actor, key, value, source_event, expected=expected, candidate_id=candidate_id
    )


def _payload(kind, content, source):
    require(kind == "experience", "invalid_argument", "仅支持研究经验向量")
    value = prompts.body(content if isinstance(content, dict) else {"text": content})
    require(
        isinstance(value["text"], str) and 0 < len(value["text"].strip()) <= 1500,
        "invalid_argument",
        "经验摘要须在 1500 字以内",
    )
    return {"kind": kind, **value, "assessment": "unconfirmed", "source": source, "schema_version": 2}


def enqueue(
    session, *, workspace, actor, source_event, kind, content, source, logical=None, expected=0, validity=None
):
    from finance_multiagent.infrastructure.persistence.memory_commands import enqueue as schedule

    return schedule(
        session,
        workspace=workspace,
        actor=actor,
        source_event=source_event,
        kind=kind,
        content=content,
        source=source,
        logical=logical,
        expected=expected,
        validity=validity,
        authorized=_workspace,
        enabled=allowed_workspace,
        make_payload=_payload,
    )


def claim_job(session):
    from finance_multiagent.infrastructure.persistence.memory_commands import claim_job as claim
    from finance_multiagent.application.operations.release import permit_work

    return claim(session, permit_work)


def _publish(job):
    try:
        return _publish_candidate(job)
    except DomainError:
        # A delete may race a provider request. Queue physical deletion again
        # after the request returns; the SQL tombstone already blocks recall.
        with session_factory()() as session:
            if session.get(MemoryTombstone, job.logical_id):
                from finance_multiagent.infrastructure.events.outbox import enqueue

                enqueue(
                    session,
                    "memory.deleted",
                    {
                        "workspace_id": str(job.workspace_id),
                        "logical_id": str(job.logical_id),
                        "collection": embedding.provider().collection,
                    },
                )
                session.commit()
        raise


def _publish_candidate(job):
    from finance_multiagent.harness.capabilities.memory.publication import publish_candidate
    from finance_multiagent.infrastructure.persistence.memory_publication import PublicationStore
    from finance_multiagent.harness.ports.memory import Publication

    payload = dict(job.payload)
    signature = job.payload_hash
    if payload.get("kind") != "experience":
        # Legacy pending jobs retain their original idempotency hash in the queue.
        from finance_multiagent.shared.serialization import digest

        payload["kind"] = "experience"
        signature = digest(payload)
    snapshot = Publication(
        job.id,
        job.logical_id,
        job.workspace_id,
        job.actor_id,
        job.expected_revision,
        job.attempts,
        payload,
        signature,
        job.source_event_id,
    )

    def permitted(session, actor, workspace):
        return _workspace(session, actor, workspace) and _generated_available(
            session, (job.payload.get("source") or {}).get("candidate_id"), actor
        )

    return publish_candidate(
        snapshot,
        store=PublicationStore(permitted, allowed_workspace),
        enabled=allowed_workspace,
        embedding=embedding.provider,
        vectors=Vectors,
    )


def process_one():
    with session_factory()() as session:
        job = claim_job(session)
    if job is None:
        return False
    try:
        _publish(job)
    except DomainError as error:
        with session_factory()() as session:
            row = session.get(MemoryJob, job.id, with_for_update=True)
            if row and row.status == "running" and row.attempts == job.attempts:
                permanent = error.code in {
                    "permission_denied",
                    "stale_version",
                    "embedding_contract",
                    "memory_deleted",
                }
                row.status = "failed" if permanent or row.attempts >= 6 else "pending"
                row.error, row.lease_until = error.code, None
                row.available_at = now() + timedelta(seconds=2**row.attempts)
                session.commit()
    return True


def list_vectors(session, workspace):
    heads = list(
        session.scalars(
            select(MemoryHead)
            .where(MemoryHead.workspace_id == workspace, MemoryHead.deleted_at.is_(None))
            .order_by(MemoryHead.updated_at.desc(), MemoryHead.logical_id)
            .limit(32)
        )
    )
    collections = {}
    for head in heads:
        collections.setdefault(head.collection, []).append(head.point_id)
    payloads, unavailable = {}, False
    for name, points in collections.items():
        try:
            payloads[name] = Vectors(name).read_many(points)
        except DomainError as error:
            if error.code != "memory_unavailable":
                raise
            unavailable = True
    keys = [head.logical_id for head in heads]
    current = _current_heads(session, workspace, keys)
    result = []
    for key in keys:
        head = current.get(key)
        if head:
            value = payloads.get(head.collection, {}).get(str(head.point_id), {})
            if (
                _valid(head, head.point_id, value, workspace)
                and _generated_available(session, head.candidate_id, None)
            ):
                result.append((head, value))
    return result, unavailable


def vector_detail(session, head):
    value = Vectors(head.collection).read(head.point_id)
    point, workspace = head.point_id, head.workspace_id
    current = session.get(MemoryHead, head.logical_id, populate_existing=True)
    return (
        value
        if _valid(current, point, value or {}, workspace)
        and _generated_available(session, head.candidate_id, None)
        else None
    )


def semantic_lookup(workspace, actor, query):
    if not allowed_workspace(workspace) or not query.strip():
        return []
    embed = embedding.provider()
    with session_factory()() as session:
        if not _workspace(session, actor, workspace):
            return []
        point_ids = list(
            session.scalars(
                select(MemoryHead.point_id)
                .where(
                    MemoryHead.workspace_id == workspace,
                    MemoryHead.deleted_at.is_(None),
                    MemoryHead.collection == embed.collection,
                )
                .order_by(MemoryHead.updated_at.desc())
                .limit(4096)
            )
        )
    if not point_ids:
        return []
    points = Vectors(embed.collection).query(embed.embed(query), workspace, point_ids)
    found = []
    with session_factory()() as session:
        if not _workspace(session, actor, workspace):
            return []
        heads = _current_heads(
            session,
            workspace,
            (_logical_id((point.get("payload") or {}).get("logical_id")) for point in points),
        )
        for point in points:
            payload = point.get("payload") or {}
            logical = _logical_id(payload.get("logical_id"))
            head = heads.get(logical)
            if _valid(head, point.get("id"), payload, workspace) and _generated_available(
                session, head.candidate_id, actor
            ):
                source = payload.get("source") or {}
                found.append(
                    {
                        "id": str(logical),
                        "kind": "experience",
                        "revision": head.revision,
                        **prompts.body(payload),
                        "assessment": payload.get("assessment"),
                        "valid_until": payload.get("valid_until"),
                        "confidence": source.get("confidence"),
                        "evidence_status": source.get("evidence_status", "unverified"),
                    }
                )
    return found


def recall_for_run(workspace, actor, query, plan):
    ident = UUID(str(actor))
    try:
        return semantic_lookup(workspace, ident, query)
    except DomainError as exc:
        if plan is None:
            import logging

            logging.getLogger(__name__).warning("memory.recall_degraded %s", exc.code)
            return []
        from finance_multiagent.application.research.root_state import emit
        from finance_multiagent.infrastructure.persistence.roots import locked

        with session_factory()() as session:
            locked(session, plan)
            emit(session, plan, "memory.recall_degraded", {"reason": exc.code})
            session.commit()
        return []


def refresh_recalled(workspace, actor, cached):
    ident = UUID(str(actor))
    with session_factory()() as session:
        if not _workspace(session, ident, workspace):
            return []
        structured = [
            {
                "id": str(i.logical_id),
                "kind": "preference",
                "revision": i.revision,
                "key": i.key,
                "text": i.content["text"],
                "conditions": i.content.get("conditions", ""),
                "confidence": i.content.get("confidence"),
            }
            for i in preferences(session, workspace, ident)
        ]
        verified = []
        if allowed_workspace(workspace):
            candidates = [
                (item, _logical_id(item.get("id"))) for item in cached or [] if isinstance(item, dict)
            ]
            heads = _current_heads(session, workspace, (key for _, key in candidates))
            stamp = now()
            for item, key in candidates:
                head = heads.get(key)
                if (
                    head
                    and not head.deleted_at
                    and head.workspace_id == workspace
                    and head.revision == item.get("revision")
                    and _unexpired(item.get("valid_until"), stamp)
                ):
                    if _generated_available(session, head.candidate_id, ident):
                        verified.append(item)
        return structured + verified


def _generated_available(session, logical, actor):
    from finance_multiagent.infrastructure.persistence.models.memory_generation import MemoryCandidate
    from finance_multiagent.application.workspaces.memory_generation import source_access

    if not logical:
        return True
    row = session.get(MemoryCandidate, UUID(str(logical)))
    if row is None:
        return False
    try:
        if row.status in {"deleted", "rejected", "restricted", "expired", "suppressed"}:
            return False
        source_access(session, row)
        return actor is None or _workspace(session, actor, row.workspace_id)
    except DomainError:
        return False


def required_memory(workspace, actor, references):
    from finance_multiagent.shared.ids import decode_id

    with session_factory()() as session:
        actor_id = UUID(str(actor))
        require(
            _workspace(session, actor_id, workspace),
            "memory_required_unavailable",
            "无法访问当前研究所需记忆",
        )
        result = []
        for reference in references:
            logical = decode_id("mem", reference)
            row = session.scalar(
                select(StructuredMemory).where(
                    StructuredMemory.logical_id == logical,
                    StructuredMemory.workspace_id == workspace,
                    StructuredMemory.current.is_(True),
                )
            )
            if row and _generated_available(session, row.candidate_id, actor_id):
                result.append({"id": reference, "revision": row.revision, "text": row.content["text"]})
                continue
            head = session.get(MemoryHead, logical)
            value = None
            if head and head.workspace_id == workspace and allowed_workspace(workspace):
                try:
                    value = vector_detail(session, head)
                except DomainError:
                    pass
            require(
                value, "memory_required_unavailable", "所需记忆已失效或暂不可访问", {"memory_id": reference}
            )
            result.append(
                {
                    "id": reference,
                    "revision": head.revision,
                    "text": prompts.embedding_text(value),
                    "assessment": value["assessment"],
                }
            )
        return result


def leader_tools(turn):
    from finance_multiagent.application.conversations.queue import guard_write
    from finance_multiagent.application.research.agent_tools import wrapped
    from finance_multiagent.application.research.agent_tools import Search

    raw_actor = (turn.input_json or {}).get("initiator_id")
    if not raw_actor:
        return []
    actor = UUID(raw_actor)
    lease = turn.lease_token

    def search(payload):
        with session_factory()() as session:
            guard_write(session, turn, lease)
            require(_workspace(session, actor, turn.workspace_id), "permission_denied", "工作区记忆不可访问")
        rows = (
            semantic_lookup(turn.workspace_id, actor, payload.query.strip()) if payload.query.strip() else []
        )
        actual = refresh_recalled(turn.workspace_id, actor, rows)
        return [
            prompts.projection(item)
            for item in actual
            if item["kind"] != "preference" or payload.query in item["text"]
        ]

    return [wrapped("memory_search", "检索当前工作区的偏好和有效研究经验", Search, search)]
