"""Distributed rate limiting and single-probe recovery for external MCP calls."""
from uuid import uuid4
from redis.exceptions import RedisError

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.infrastructure.cache.redis import redis_client
from finance_multiagent.shared.serialization import digest

_ALLOW = """
if redis.call('EXISTS', KEYS[1]) == 1 then return -1 end
if redis.call('EXISTS', KEYS[2]) == 1 then
    if redis.call('EXISTS', KEYS[3]) == 1 then return -1 end
end
local n = redis.call('INCR', KEYS[4])
if n == 1 then redis.call('EXPIRE', KEYS[4], 60) end
if n <= 20 and redis.call('EXISTS', KEYS[2]) == 1 then
    redis.call('SET', KEYS[3], ARGV[1], 'EX', 180)
end
return n
"""
_SETTLE = """
local probing = redis.call('GET', KEYS[3])
if probing and probing ~= ARGV[1] then return end
if redis.call('EXISTS', KEYS[2]) == 1 and not probing then return end
if probing then redis.call('DEL', KEYS[3]) end
if ARGV[2] == 'failure' then
    local n = redis.call('INCR', KEYS[5])
    if n == 1 then redis.call('EXPIRE', KEYS[5], 60) end
    if probing or n >= 5 then
        redis.call('SET', KEYS[1], '1', 'EX', 60)
        redis.call('SET', KEYS[2], '1', 'EX', 86400)
    end
elseif ARGV[2] == 'success' then
    redis.call('DEL', KEYS[2], KEYS[5])
end
"""


def key(workspace, tool, contract):
    return "fma:mcp:" + digest([str(workspace), tool, contract])[7:]


def _eval(script, scope, *args):
    keys = [scope + suffix for suffix in (":open", ":recovery", ":probe", ":hits", ":failures")]
    try:
        with redis_client() as client:
            return client.eval(script, len(keys), *keys, *args)
    except RedisError as exc:
        raise DomainError("gateway_unavailable", "工具网关共享限流服务不可用") from exc


def admit(scope):
    ticket = uuid4().hex
    used = _eval(_ALLOW, scope, ticket)
    if used == -1:
        raise DomainError("circuit_open", "当前授权范围内的数据源已熔断", retryable=True)
    if used > 20:
        raise DomainError("rate_limited", "当前授权范围内的数据源请求过于频繁", retryable=True)
    return ticket


def settle(scope, ticket, *, failed):
    outcome = "neutral" if failed is None else "failure" if failed else "success"
    _eval(_SETTLE, scope, ticket, outcome)
