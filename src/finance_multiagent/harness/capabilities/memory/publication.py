"""Publish a versioned vector between two fenced storage operations."""
from .policy import _identity
from .prompts import embedding_text
from finance_multiagent.shared.errors import require


def publish_candidate(job, *, store, enabled, embedding, vectors):
    store.preflight(job)
    require(enabled(job.workspace_id),"embedding_unavailable","此工作区的记忆向量服务暂未启用")
    embed = embedding()
    version = job.expected_revision + 1
    point = _identity("qdrant-point",job.logical_id,version,job.id,embed.collection)
    data = {**job.payload,"workspace_id":str(job.workspace_id),"logical_id":str(job.logical_id),
            "revision":version,"content_hash":job.payload_hash,"source_event_id":str(job.source_event_id)}
    index = vectors(embed.collection)
    index.publish(point,embed.embed(embedding_text(job.payload)),data)
    store.publish_head(job, version, point, embed.collection)
