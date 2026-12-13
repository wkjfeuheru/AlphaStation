import os
from urllib.parse import quote

from finance_multiagent.infrastructure.cache.redis import redis_client


def save_secret(value) -> str:
    ref = "sec:" + os.urandom(16).hex()
    with redis_client() as client:
        client.set("fma:secret:" + ref, value)
    return ref


def read_secret(ref):
    if not ref:
        return None
    if ref.startswith("env:"):
        return os.getenv(ref.removeprefix("env:")) or None
    with redis_client() as client:
        raw = client.get("fma:secret:" + ref)
    if raw is None:
        return None
    return raw.decode() if isinstance(raw, bytes) else str(raw)


def delete_secret(ref):
    if not ref or ref.startswith("env:"):
        return
    with redis_client() as client:
        client.delete("fma:secret:" + ref)


def postgres_dsn():
    user = quote(os.environ["POSTGRES_USER"], safe="")
    password = quote(os.environ["POSTGRES_PASSWORD"], safe="")
    database = quote(os.environ["POSTGRES_DB"], safe="")
    return f"postgresql://{user}:{password}@postgres:5432/{database}?sslmode=disable"
