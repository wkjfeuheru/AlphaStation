from ...shared.ids import encode_id
from ...shared.serialization import iso, money

def owner_ref(user):
    return {"id": encode_id("us", user.id), "display_name": user.display_name}

def workspace_body(row, owner, counts, can_change_root):
    bound = bool(row.root_path)
    return {
        "id": encode_id("ws", row.id), "name": row.name, "goal": row.goal,
        "tickers": list(row.tickers or []),
        "turn_warn_cny": money(row.turn_warn_cny), "turn_limit_cny": money(row.turn_limit_cny),
        "root_path": row.root_path, "root_status": "bound" if bound else "unbound",
        "can_change_root": can_change_root, "owner": owner_ref(owner), "status": row.status,
        "pinned": row.pinned, "counts": counts, "last_activity_at": iso(row.last_activity_at),
        "archived_at": iso(row.archived_at), "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at), "version": row.version,
    }

def file_body(row):
    return {
        "id": encode_id("file", row.id), "workspace_id": encode_id("ws", row.workspace_id),
        "path": row.path, "name": row.name, "mime": row.mime, "size_bytes": row.size_bytes,
        "sha256": row.sha256, "removed_at": iso(row.removed_at), "origin": row.origin,
        "readonly": row.readonly, "created_at": iso(row.created_at),
    }
