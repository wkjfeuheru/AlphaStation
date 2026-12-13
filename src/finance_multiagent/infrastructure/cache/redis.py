"""Process-local Redis connection pool and explicit shutdown."""
from functools import lru_cache
from redis import ConnectionPool, Redis

@lru_cache(maxsize=1)
def _redis_pool():
    return ConnectionPool(host="redis", socket_connect_timeout=2, socket_timeout=3)


def redis_client():
    return Redis(connection_pool=_redis_pool())


def close():
    if _redis_pool.cache_info().currsize:
        _redis_pool().disconnect()
        _redis_pool.cache_clear()
