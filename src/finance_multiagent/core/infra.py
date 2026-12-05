"""Connections shared by deployment initialization and health probes."""
import os

from minio import Minio
from functools import lru_cache
from redis import ConnectionPool, Redis
from sqlalchemy import URL
from urllib3 import PoolManager, Timeout


def database_url():
    return URL.create("postgresql+psycopg", username=os.environ["POSTGRES_USER"],
                      password=os.environ["POSTGRES_PASSWORD"], host="postgres",
                      database=os.environ["POSTGRES_DB"], query={"connect_timeout": "3"})


def object_store():
    return Minio("minio:9000", access_key=os.environ["MINIO_ROOT_USER"],
                 secret_key=os.environ["MINIO_ROOT_PASSWORD"], secure=False,
                 http_client=PoolManager(timeout=Timeout(connect=2, read=3), retries=False))


@lru_cache(maxsize=1)
def _redis_pool():
    return ConnectionPool(host="redis", socket_connect_timeout=2, socket_timeout=3)


def redis_client():
    return Redis(connection_pool=_redis_pool())


def bucket_name():
    return os.environ["OBJECT_BUCKET"]
