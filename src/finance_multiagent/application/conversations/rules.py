import hashlib
import json

from finance_multiagent.shared.errors import DomainError


def idempotency_identity(header, client_msg_id):
    if client_msg_id is not None and not isinstance(client_msg_id, str):
        raise DomainError("invalid_argument", "client_msg_id 须为字符串")
    key = (header or "").strip() or (client_msg_id or "").strip()
    if not key:
        raise DomainError("invalid_argument", "发送消息需要 Idempotency-Key 或 client_msg_id")
    return key


def request_fingerprint(content, attachments, skill_refs):
    payload = {"content": content, "attachments": list(attachments or []), "skill_refs": skill_refs or []}
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def bind_attachments(requested, known, workspace_id):
    bound = []
    for file_id in requested:
        row = known.get(file_id)
        if row is None or row["workspace_id"] != workspace_id or not row["active"]:
            raise DomainError("not_found", "附件不存在或不属于当前工作区", {"file_id": file_id})
        bound.append({"file_id": file_id, "sha256": row["sha256"]})
    return bound
