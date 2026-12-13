from finance_multiagent.infrastructure.storage.objects import bucket_name
from finance_multiagent.infrastructure.storage.objects import object_store
from finance_multiagent.shared.errors import require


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


def artifact_available(row):
    """Check the exact stored object and digest, propagating transport errors for retry."""
    from minio.error import S3Error

    try:
        return bool(read_artifact(row))
    except S3Error as exc:
        if exc.code in {"NoSuchKey", "NoSuchVersion", "AccessDenied"}:
            return False
        raise
