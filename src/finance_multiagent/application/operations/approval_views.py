from finance_multiagent.shared.serialization import iso
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.clock import now


def brief(a, sha256):
    return {
        "id": encode_id("apr", a.id),
        "plan_id": encode_id("pl", a.plan_id),
        "task_id": encode_id("tk", a.task_id),
        "artifact_id": encode_id("art", a.artifact_id),
        "artifact_version": a.artifact_version,
        "artifact_content_hash": sha256,
        "status": a.status,
        "due_at": iso(a.due_at),
        "created_at": iso(a.created_at),
        "overdue": a.status == "expired" or bool(a.status == "pending" and a.due_at and a.due_at < now()),
    }
