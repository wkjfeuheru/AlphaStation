"""Event-driven personal preferences and workspace-scoped semantic memory."""
from datetime import datetime, timedelta
import os
import re
from uuid import UUID, uuid5, NAMESPACE_URL

from sqlalchemy import select, text

from finance_multiagent.data import embedding
from finance_multiagent.data.memory_vectors import Vectors
from finance_multiagent.db.knowledge import MemoryHead, MemoryJob, StructuredMemory
from finance_multiagent.db.models import Plan, User, Workspace
from finance_multiagent.db.session import session_factory
from ..core.domain import DomainError
from ..core.ids import new_uuid
from finance_multiagent.services.access import can_access_workspace
from ..core.clock import now
from finance_multiagent.services.task_graph import digest, require


def allowed_workspace(workspace):
    selected = {value.strip() for value in os.getenv("FMA_S5_EMBED_WORKSPACES","").split(",") if value.strip()}
    return embedding.enabled() and str(workspace) in selected


def _identity(namespace, *parts):
    return uuid5(NAMESPACE_URL, "/".join(("finance-multiagent",namespace,*map(str,parts))))


def _lock(session, identity):
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name,21321))"), {"name":"memory:"+str(identity)})


def _workspace(session, ident, workspace):
    user = session.get(User, ident, populate_existing=True)
    ws = session.get(Workspace, workspace, populate_existing=True)
    return bool(user and user.status == "active" and ws and ws.status == "active"
                and can_access_workspace(user, ws))


def preferences(session, actor):
    return list(session.scalars(select(StructuredMemory).where(
        StructuredMemory.user_id == actor, StructuredMemory.current.is_(True))
        .order_by(StructuredMemory.created_at.desc()).limit(32)))


def write_preference(session, actor, content, source_event, *, logical_id=None, expected=None):
    require(isinstance(content,str) and 0 < len(content.strip()) <= 1500,
            "invalid_argument", "研究偏好必须是 1–1500 字的文本")
    logical_id = logical_id or _identity("preference", actor, source_event)
    _lock(session, logical_id)
    duplicate = session.scalar(select(StructuredMemory).where(StructuredMemory.source_event_id == source_event))
    value = {"text":content.strip()}
    if duplicate:
        require(duplicate.user_id == actor and duplicate.logical_id == logical_id and duplicate.content == value,
                "idempotency_conflict", "记忆事件已用于不同的内容")
        return duplicate
    current = session.scalar(select(StructuredMemory).where(
        StructuredMemory.logical_id == logical_id, StructuredMemory.current.is_(True)).with_for_update())
    require(not current or current.user_id == actor, "not_found", "该个人记忆不可访问")
    version = current.revision if current else 0
    require(expected is None or expected == version, "stale_version", "记忆版本已变更", {"revision":version})
    if current:
        current.current = False
        session.flush()
    row = StructuredMemory(id=new_uuid(), user_id=actor, logical_id=logical_id, revision=version+1,
                           content=value, source_event_id=source_event, current=True, created_at=now())
    session.add(row)
    session.flush()
    return row


_EXPLICIT = re.compile(r"^\s*(?:以后默认|今后默认|以后都请|请记住|请把以下设为长期偏好|请将以下设为我的长期偏好)[：:]?\s*(.+)$", re.S)


def explicit_preference(session, actor, origin, objective):
    match = _EXPLICIT.fullmatch(objective or "")
    if not match or not 0 < len(match.group(1).strip()) <= 1500:
        return None
    content = match.group(1).strip()
    logical = (_identity("answer-length",actor) if re.fullmatch(r"(?:简短|简洁|详细|详尽)(?:回答|回复|说明)[。！]?",content)
               else None)
    return write_preference(session, actor, content, _identity("explicit", origin), logical_id=logical)


def observe_input(session, workspace, actor, origin, content):
    pref = explicit_preference(session, actor, origin, content)
    if pref or not allowed_workspace(workspace):
        return pref
    match = re.fullmatch(r"\s*(纠正|更正|失败样例|失败案例)[：:]?\s*(.{2,1450})", content, re.S)
    if match:
        kind = "correction" if match[1] in {"纠正","更正"} else "failure"
        return enqueue(session, workspace=workspace, actor=actor, source_event=_identity(kind,origin),
                       kind=kind, content=match[2].strip(), source={"input_id":str(origin),"scope":"workspace"})


def _payload(kind, content, source):
    require(kind in {"experience","method","conclusion","correction","failure"}, "invalid_argument", "无效记忆分类")
    require(isinstance(content,str) and 0 < len(content.strip()) <= 1500,
            "invalid_argument", "经验正文须在 1500 字以内")
    return {"kind":kind, "text":content.strip(), "assessment":"method_only" if kind == "method" else "unconfirmed",
            "source":source}


def enqueue(session, *, workspace, actor, source_event, kind, content, source, logical=None, expected=0, validity=None):
    require(_workspace(session, actor, workspace), "permission_denied", "工作区不可写入记忆")
    require(allowed_workspace(workspace), "embedding_unavailable", "此工作区未开通 DashScope 语义记忆")
    logical = logical or _identity("experience", workspace, source_event)
    payload = _payload(kind,content,source)
    if kind == "conclusion":
        require(validity and validity > now(), "invalid_argument", "时效性结论须声明有效期")
    payload["valid_until"] = validity.isoformat() if validity else None
    _lock(session, logical)
    signature = digest(payload)
    prior = session.scalar(select(MemoryJob).where(MemoryJob.source_event_id == source_event))
    if prior:
        require(prior.logical_id == logical and prior.workspace_id == workspace and prior.actor_id == actor
                and prior.payload_hash == signature and prior.expected_revision == expected,
                "idempotency_conflict", "记忆写入事件已用于其他内容")
        return prior
    head = session.get(MemoryHead,logical)
    require(not head or head.workspace_id == workspace, "not_found", "工作区记忆不存在")
    require((head.revision if head else 0) == expected, "stale_version", "工作区记忆版本已变化")
    # Serialize corrections before the provider call, including across workers.
    busy = session.scalar(select(MemoryJob.id).where(MemoryJob.logical_id == logical,
                           MemoryJob.status.in_(["pending","running"])).limit(1))
    require(not busy, "state_conflict", "此记忆已有待发布版本")
    row = MemoryJob(id=new_uuid(), source_event_id=source_event, workspace_id=workspace, actor_id=actor,
                    logical_id=logical, expected_revision=expected, payload=payload, payload_hash=signature,
                    status="pending", attempts=0, available_at=now(), created_at=now())
    session.add(row)
    session.flush()
    return row


def completed(session, event):
    """A runtime event contributes a bounded method summary without source excerpts."""
    plan = session.get(Plan, event.plan_id)
    info = (plan.root_spec or {}) if plan else {}
    if not plan or plan.execution_status != "SUCCEEDED" or not allowed_workspace(plan.workspace_id):
        return
    actor = UUID(info["initiator_id"]) if info.get("initiator_id") else None
    if not actor or not _workspace(session, actor, plan.workspace_id):
        return
    from finance_multiagent.services.dynamic_plan import rows
    tasks = rows(session,plan)
    verified = sum(task.status == "SUCCEEDED" for task in tasks.values())
    from collections import Counter
    profiles = Counter((task.profile or task.brief.get("tool") or task.kind)[:80]
                       for task in tasks.values() if task.status == "SUCCEEDED")
    steps = "、".join(f"{role} × {count}" for role,count in profiles.most_common(12)) or "主 Agent 直接完成"
    from ..db.execution import ToolInvocation
    tools = list(session.scalars(select(ToolInvocation.tool).where(ToolInvocation.plan_id==plan.id,
                 ToolInvocation.status=="succeeded").distinct().order_by(ToolInvocation.tool).limit(8)))
    used = "、".join(tool[:80] for tool in tools) or "无已结算的工具调用"
    mode = plan.execution_mode
    if mode:
        enqueue(session,workspace=plan.workspace_id,actor=actor,source_event=event.id,kind="method",
                content=f"执行方式 {mode}。完成步骤 {verified}/{len(tasks)}，分工 {steps[:400]}；已使用 {used}。"
                        f"适用范围限于相同研究类型 {(plan.orchestration or {}).get('budget_policy',{}).get('research_type','default')}，须重新核对当期数据。",
                source={"plan_id":str(plan.id),"event_id":str(event.id)})


def claim_job(session):
    from sqlalchemy import or_
    from .release_control import permit_work

    if not permit_work(session):
        return None
    entry = session.scalar(select(MemoryJob).where(MemoryJob.available_at <= now(),
        or_(MemoryJob.status == "pending", (MemoryJob.status=="running") & (MemoryJob.lease_until < now())))
        .order_by(MemoryJob.available_at,MemoryJob.id).limit(1).with_for_update(skip_locked=True))
    if not entry:
        return None
    if entry.attempts >= 6:
        entry.status, entry.error = "failed","retry_exhausted"
        session.commit()
        return None
    entry.status, entry.lease_until = "running", now()+timedelta(seconds=90)
    entry.attempts += 1
    session.commit()
    return entry


def _publish(job):
    with session_factory()() as session:
        require(_workspace(session,job.actor_id,job.workspace_id),
                "permission_denied", "此工作区的云端记忆写入授权已失效")
    require(allowed_workspace(job.workspace_id),"embedding_unavailable","此工作区的记忆向量服务暂未启用")
    embed = embedding.provider()
    version = job.expected_revision + 1
    point = _identity("qdrant-point",job.logical_id,version,job.id,embed.collection)
    data = {**job.payload,"workspace_id":str(job.workspace_id),"logical_id":str(job.logical_id),
            "revision":version,"content_hash":job.payload_hash,"source_event_id":str(job.source_event_id)}
    index = Vectors(embed.collection)
    index.publish(point,embed.embed(job.payload["text"]),data)
    with session_factory()() as session:
        _lock(session,job.logical_id)
        row = session.get(MemoryJob,job.id,with_for_update=True)
        require(row.status == "running" and row.attempts == job.attempts and row.lease_until > now(),
                "stale_execution", "记忆写入已转交")
        require(_workspace(session,job.actor_id,job.workspace_id) and allowed_workspace(job.workspace_id),
                "permission_denied", "此工作区的记忆发布授权已失效")
        head = session.get(MemoryHead,job.logical_id,with_for_update=True)
        require((head.revision if head else 0) == job.expected_revision, "stale_version","记忆版本已变化")
        if head:
            head.revision,head.point_id,head.collection,head.updated_at = version,point,embed.collection,now()
        else:
            session.add(MemoryHead(logical_id=job.logical_id,workspace_id=job.workspace_id,
                revision=version,point_id=point,collection=embed.collection,updated_at=now()))
        row.status,row.error,row.lease_until,row.payload = "published",None,None,{}
        session.commit()


def process_one():
    with session_factory()() as session:
        job = claim_job(session)
    if job is None:
        return False
    try:
        _publish(job)
    except DomainError as error:
        with session_factory()() as session:
            row = session.get(MemoryJob,job.id,with_for_update=True)
            if row and row.status == "running" and row.attempts == job.attempts:
                permanent = error.code in {"permission_denied","stale_version","embedding_contract"}
                row.status = "failed" if permanent or row.attempts >= 6 else "pending"
                row.error, row.lease_until = error.code,None
                row.available_at = now()+timedelta(seconds=2**row.attempts)
                session.commit()
    return True


def _valid(head, point, payload, workspace):
    try:
        until = payload.get("valid_until")
        return bool(head and str(head.point_id)==str(point) and head.workspace_id==workspace
                    and payload["workspace_id"]==str(workspace) and payload["logical_id"]==str(head.logical_id)
                    and payload["revision"]==head.revision and (not until or datetime.fromisoformat(until)>now()))
    except (KeyError,TypeError,ValueError):
        return False


def list_vectors(session, workspace):
    heads = list(session.scalars(select(MemoryHead).where(MemoryHead.workspace_id == workspace)
                                .order_by(MemoryHead.updated_at.desc(), MemoryHead.logical_id).limit(32)))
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
    current = {head.logical_id: head for head in session.scalars(select(MemoryHead).where(
        MemoryHead.workspace_id == workspace, MemoryHead.logical_id.in_(keys))
        .execution_options(populate_existing=True))} if keys else {}
    result = []
    for key in keys:
        head = current.get(key)
        if head:
            value = payloads.get(head.collection, {}).get(str(head.point_id), {})
            if _valid(head, head.point_id, value, workspace):
                result.append((head, value))
    return result, unavailable


def vector_detail(session,head):
    value = Vectors(head.collection).read(head.point_id)
    point, workspace = head.point_id,head.workspace_id
    current = session.get(MemoryHead,head.logical_id,populate_existing=True)
    return value if _valid(current,point,value or {},workspace) else None


def semantic_lookup(workspace, actor, query):
    if not allowed_workspace(workspace):
        return []
    embed = embedding.provider()
    with session_factory()() as session:
        if not _workspace(session,actor,workspace):
            return []
        items = list(session.scalars(select(MemoryHead).where(MemoryHead.workspace_id==workspace,
                    MemoryHead.collection==embed.collection).order_by(MemoryHead.updated_at.desc()).limit(4096)))
    if not items:
        return []
    points = Vectors(embed.collection).query(embed.embed(query),workspace,[row.point_id for row in items])
    found = []
    with session_factory()() as session:
        if not _workspace(session,actor,workspace):
            return []
        for point in points:
            payload = point.get("payload") or {}
            try:
                logical = UUID(payload["logical_id"])
            except (KeyError,ValueError,TypeError):
                continue
            head = session.get(MemoryHead,logical,populate_existing=True)
            if _valid(head,point.get("id"),payload,workspace):
                found.append({"id":str(logical),"kind":payload["kind"],"revision":head.revision,
                              "text":payload["text"][:600],"assessment":payload.get("assessment"),
                              "valid_until":payload.get("valid_until")})
    return found


def recall_for_run(workspace, actor, query, plan):
    ident = UUID(str(actor))
    try:
        return semantic_lookup(workspace,ident,query)
    except DomainError as exc:
        from finance_multiagent.services.root_execution import emit, locked
        with session_factory()() as session:
            locked(session,plan)
            emit(session,plan,"memory.recall_degraded",{"reason":exc.code})
            session.commit()
        return []


def refresh_recalled(workspace, actor, cached):
    ident = UUID(str(actor))
    with session_factory()() as session:
        if not _workspace(session,ident,workspace):
            return []
        structured = [{"id":str(i.logical_id),"kind":"preference","revision":i.revision,"text":i.content["text"][:600]}
                      for i in preferences(session,ident)[:8]]
        verified = []
        if allowed_workspace(workspace):
            for item in cached or []:
                head = session.get(MemoryHead,UUID(item["id"]),populate_existing=True)
                until = item.get("valid_until")
                if head and head.workspace_id == workspace and head.revision == item["revision"] and (
                        not until or datetime.fromisoformat(until)>now()):
                    verified.append(item)
        return structured+verified


def required_memory(workspace, actor, references):
    from ..core.ids import decode_id
    with session_factory()() as session:
        actor_id = UUID(str(actor))
        require(_workspace(session,actor_id,workspace),"memory_required_unavailable","无法访问当前研究所需记忆")
        result = []
        for reference in references:
            logical = decode_id("mem",reference)
            row = session.scalar(select(StructuredMemory).where(StructuredMemory.logical_id==logical,
                                    StructuredMemory.user_id==actor_id,StructuredMemory.current.is_(True)))
            if row:
                result.append({"id":reference,"revision":row.revision,"text":row.content["text"]})
                continue
            head = session.get(MemoryHead,logical)
            value = None
            if head and head.workspace_id==workspace and allowed_workspace(workspace):
                try:
                    value = vector_detail(session,head)
                except DomainError:
                    pass
            require(value,"memory_required_unavailable","所需记忆已失效或暂不可访问",{"memory_id":reference})
            result.append({"id":reference,"revision":head.revision,"text":value["text"],
                           "assessment":value["assessment"]})
        return result


def leader_tools(turn):
    from finance_multiagent.agent.runtime import ToolCall
    from finance_multiagent.services.turn_queue import guard_write
    from finance_multiagent.services.subagent_tools import wrapped, Search

    raw_actor = (turn.input_json or {}).get("initiator_id")
    if not raw_actor:
        return []
    actor = UUID(raw_actor)
    lease = turn.lease_token

    def search(payload):
        with session_factory()() as session:
            guard_write(session,turn,lease)
            require(_workspace(session,actor,turn.workspace_id),"permission_denied","工作区记忆不可访问")
        rows = semantic_lookup(turn.workspace_id,actor,payload.query.strip()) if payload.query.strip() else []
        actual = refresh_recalled(turn.workspace_id,actor,rows)
        return [item for item in actual if item["kind"]!="preference" or payload.query in item["text"]]

    return [wrapped("memory_search","检索当前用户的偏好及该工作区的有效研究经验",Search,search)]
