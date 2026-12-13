import os
from uuid import UUID, uuid4

import pytest

pytestmark = pytest.mark.skipif(os.getenv("FMA_S5_TEST") != "1", reason="isolated database required")


def test_deleted_preference_cannot_reappear_from_old_input_event(factory, planned):
    from finance_multiagent.application.research import memory as memory
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.shared.errors import DomainError
    event = uuid4()
    with factory() as session:
        plan = session.get(Plan, planned)
        actor = UUID(plan.root_spec["initiator_id"])
        row = memory.write_preference(session, plan.workspace_id, actor, "response.detail_level", {"text":"简洁回答"}, event, expected=0)
        logical = row.logical_id
        session.commit()
        memory.delete_memory(session, actor, logical, expected=1)

        session.commit()
        assert not memory.preferences(session, plan.workspace_id, actor)
        with pytest.raises(DomainError) as error:
            memory.write_preference(session, plan.workspace_id, actor, "response.detail_level", {"text":"简洁回答"}, event, expected=0)
        assert error.value.code == "memory_deleted"
        with pytest.raises(DomainError):
            memory.delete_memory(session, uuid4(), logical, expected=1)
        # The same user's repeated DELETE remains idempotent.
        memory.delete_memory(session, actor, logical, expected=1)


def test_delete_fences_an_inflight_vector_publication_and_erases_both_versions(factory, planned, monkeypatch):
    from finance_multiagent.application.research import memory as memory
    from finance_multiagent.infrastructure.storage import embedding
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryHead
    from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryJob
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.shared.clock import now
    from datetime import timedelta
    from types import SimpleNamespace
    with factory() as session:
        plan = session.get(Plan, planned)
        actor, workspace = UUID(plan.root_spec["initiator_id"]), plan.workspace_id
    monkeypatch.setenv("FMA_S5_SEMANTIC_MEMORY", "1")
    monkeypatch.setenv("FMA_S5_EMBED_WORKSPACES", str(workspace))
    provider = SimpleNamespace(collection="fma_memory_deletion_64", embed=lambda text: [.1] * 64)
    monkeypatch.setattr(embedding, "provider", lambda: provider)
    with factory() as session:
        job = memory.enqueue(session, workspace=workspace, actor=actor, source_event=uuid4(), kind="experience",
                             content="比较同口径数据", source={"fixture": True})
        job.status, job.attempts, job.lease_until = "running", 1, now() + timedelta(seconds=60)
        session.commit()
    memory._publish(job)
    with factory() as session:
        head = session.get(MemoryHead, job.logical_id)
        old_point = head.point_id
        correction = memory.enqueue(session, workspace=workspace, actor=actor, source_event=uuid4(), kind="experience",
            content="先核对数据期间", source={"fixture": True}, logical=head.logical_id, expected=1)
        correction.status, correction.attempts, correction.lease_until = "running", 1, now() + timedelta(seconds=60)
        session.commit()
    publish = memory.Vectors.publish
    points = []
    def racing_publish(index, point, vector, payload):
        publish(index, point, vector, payload)
        points.append(point)
        with factory() as session:
            memory.delete_memory(session, actor, job.logical_id, expected=1)
            session.commit()
    monkeypatch.setattr(memory.Vectors, "publish", racing_publish)
    with pytest.raises(DomainError) as error:
        memory._publish(correction)
    assert error.value.code == "memory_deleted"
    assert memory.semantic_lookup(workspace, actor, "数据") == []
    index = memory.Vectors(provider.collection)
    assert index.read(old_point) is None and index.read(points[0]) is None
    with factory() as session:
        assert session.get(MemoryJob, correction.id).status == "failed"
