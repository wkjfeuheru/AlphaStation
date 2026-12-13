"""MinIO byte storage construction; domain authorization is performed by callers."""
import os
from minio import Minio
from urllib3 import PoolManager, Timeout

def object_store():
    return Minio("minio:9000", access_key=os.environ["MINIO_ROOT_USER"],
                 secret_key=os.environ["MINIO_ROOT_PASSWORD"], secure=False,
                 http_client=PoolManager(timeout=Timeout(connect=2, read=3), retries=False))


def bucket_name():
    return os.environ["OBJECT_BUCKET"]

