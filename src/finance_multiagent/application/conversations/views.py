from ...shared.ids import encode_id
from ...shared.serialization import iso

def thread_body(row):
    return {
        "id": encode_id("th", row.id), "workspace_id": encode_id("ws", row.workspace_id),
        **({"scheduled_task_id": row.metadata_json["scheduled_task_id"]}
           if (getattr(row, "metadata_json", None) or {}).get("scheduled_task_id") else {}),
        "title": row.title, "status": row.status, "created_by": row.created_by,
        "last_turn_at": iso(row.last_turn_at), "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at), "version": row.version,
    }
