from ..core.infra import bucket_name, object_store
from finance_multiagent.services.task_graph import require


def read_artifact(row):
    from hashlib import sha256

    base = "s3://" + bucket_name() + "/"
    require(row.storage_uri.startswith(base), "not_found", "存储地址无效")
    response = object_store().get_object(bucket_name(), row.storage_uri[len(base) :])
    try:
        raw = response.read()
    finally:
        response.close()
        response.release_conn()
    require(sha256(raw).hexdigest() == row.sha256, "input_fingerprint_mismatch", "产物哈希校验失败")
    return raw
