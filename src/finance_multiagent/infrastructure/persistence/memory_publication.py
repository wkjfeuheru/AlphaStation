"""Memory publication transaction. External vector I/O runs outside these operations."""

from sqlalchemy import text
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryHead
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryJob
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryTombstone
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.clock import now


def _lock(session, identity):
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:name,21321))"),
        {"name": "memory:" + str(identity)},
    )


class PublicationStore:
    def __init__(self, authorized, enabled):
        self.authorized, self.enabled = authorized, enabled

    def preflight(self, job):
        with session_factory()() as session:
            require(not session.get(MemoryTombstone, job.logical_id), "memory_deleted", "记忆已删除")
            require(
                self.authorized(session, job.actor_id, job.workspace_id),
                "permission_denied",
                "此工作区的云端记忆写入授权已失效",
            )

    def publish_head(self, job, version, point, collection):
        with session_factory()() as session:
            _lock(session, job.logical_id)
            require(not session.get(MemoryTombstone, job.logical_id), "memory_deleted", "记忆已删除")
            row = session.get(MemoryJob, job.id, with_for_update=True)
            require(
                row.status == "running" and row.attempts == job.attempts and row.lease_until > now(),
                "stale_execution",
                "记忆写入已转交",
            )
            require(
                self.authorized(session, job.actor_id, job.workspace_id) and self.enabled(job.workspace_id),
                "permission_denied",
                "此工作区的记忆发布授权已失效",
            )
            head = session.get(MemoryHead, job.logical_id, with_for_update=True)
            require(
                (head.revision if head else 0) == job.expected_revision, "stale_version", "记忆版本已变化"
            )
            if head:
                head.revision, head.point_id, head.collection, head.updated_at = (
                    version,
                    point,
                    collection,
                    now(),
                )
            else:
                head = MemoryHead(
                    logical_id=job.logical_id,
                    workspace_id=job.workspace_id,
                    revision=version,
                    point_id=point,
                    collection=collection,
                    updated_at=now(),
                )
                session.add(head)
            candidate = job.payload.get("source", {}).get("candidate_id")
            from uuid import UUID

            head.candidate_id = UUID(str(candidate)) if candidate else None
            head.schema_version = job.payload.get("schema_version", 1)
            row.status, row.error, row.lease_until, row.payload = "published", None, None, {}
            session.commit()
