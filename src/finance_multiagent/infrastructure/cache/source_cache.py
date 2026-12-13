"""Shared result pointers. All Redis writes are conditional on lease ownership."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import logging
from time import monotonic, sleep
from uuid import uuid4

from redis.exceptions import RedisError
from finance_multiagent.infrastructure.cache.redis import redis_client
from finance_multiagent.shared.errors import DomainError

log = logging.getLogger(__name__)

# Inspect the entry and claim a missing key atomically. The index never contains payloads.
_ACQUIRE = """
local entry = redis.call('GET', KEYS[1])
if entry then
    redis.call('ZADD', KEYS[2], ARGV[2], KEYS[1])
    return entry
end
redis.call('ZREM', KEYS[2], KEYS[1])
if redis.call('SET', KEYS[3], ARGV[1], 'NX', 'PX', ARGV[3]) then return 1 end
return 0
"""
_WRITE = """
if redis.call('GET', KEYS[3]) ~= ARGV[1] then return -1 end
redis.call('SET', KEYS[1], ARGV[2], 'PXAT', ARGV[3])
redis.call('ZADD', KEYS[2], ARGV[4], KEYS[1])
redis.call('EXPIRE', KEYS[2], 86401)
local excess = redis.call('ZCARD', KEYS[2]) - tonumber(ARGV[5])
if excess > 0 then
    for _,key in ipairs(redis.call('ZRANGE', KEYS[2], 0, excess-1)) do
        redis.call('DEL', key)
        redis.call('ZREM', KEYS[2], key)
    end
end
return math.max(0, excess)
"""
_RELEASE = """
if redis.call('GET',KEYS[1]) == ARGV[1] then return redis.call('DEL',KEYS[1]) end
return 0
"""


@dataclass
class Slot:
    entry: dict | None = None
    owner: str | None = None
    waited: bool = False
    state: str = "bypass"


class SourceCache:
    def __init__(self, client_factory=redis_client, *, capacity=1024, lease_ms=30000):
        self.client_factory, self.capacity, self.lease_ms = client_factory, capacity, lease_ms

    @contextmanager
    def acquire(self, workspace, key, *, timeout=5.0):
        if not key:
            yield Slot()
            return
        prefix = "fma:source:v1:{" + str(workspace) + "}:"
        base = prefix + key
        keys = (base, prefix + "lru", base + ":lock")
        token = uuid4().hex
        deadline = monotonic() + timeout
        slot = Slot(state="miss")
        with self.client_factory() as client:
            try:
                while True:
                    value = client.eval(_ACQUIRE, 3, *keys, token, self._score(), self.lease_ms)
                    if value == 1:
                        slot.owner = token
                        break
                    if value != 0:
                        try:
                            entry = json.loads(value)
                            if not isinstance(entry, dict):
                                raise ValueError("invalid pointer")
                        except (ValueError, TypeError):
                            client.eval(_RELEASE, 1, base, value)
                            log.warning("Discarded malformed query cache pointer")
                            continue
                        slot.entry = entry
                        slot.state = "hit"
                        break
                    slot.waited = True
                    if monotonic() >= deadline:
                        raise DomainError("upstream_timeout", "等待相同查询超时", retryable=True)
                    sleep(min(0.05, max(0, deadline - monotonic())))
            except RedisError:
                log.warning("Query cache unavailable, deferring to upstream admission", exc_info=True)
                slot.state = "unavailable"
            try:
                yield slot
            finally:
                if slot.owner:
                    try:
                        client.eval(_RELEASE, 1, keys[2], token)
                    except RedisError:
                        log.warning("Query lease release failed, awaiting expiry", exc_info=True)

    @staticmethod
    def _score():
        from time import time_ns
        return time_ns() // 1000

    def store(self, workspace, key, slot, entry):
        prefix = "fma:source:v1:{" + str(workspace) + "}:"
        base = prefix + key
        try:
            with self.client_factory() as client:
                if slot.owner:
                    return client.eval(_WRITE, 3, base, prefix+"lru", base+":lock", slot.owner,
                                       json.dumps(entry), entry["expires_ms"], self._score(), self.capacity)
        except RedisError:
            log.warning("Query cache update failed after commit", exc_info=True)
        return 0

    def invalidate(self, workspace, key, slot):
        base = "fma:source:v1:{" + str(workspace) + "}:" + key
        try:
            with self.client_factory() as client:
                client.eval(_RELEASE, 1, base, json.dumps(slot.entry))
        except RedisError:
            log.warning("Query pointer invalidation failed", exc_info=True)
