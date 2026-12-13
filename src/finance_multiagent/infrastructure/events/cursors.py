"""Opaque, authenticated replay positions scoped to the current reader."""
import base64
import hashlib
import hmac
import json
import os
from finance_multiagent.shared.errors import DomainError


def _key():
    dedicated = os.getenv('FMA_EVENT_CURSOR_KEY')
    if dedicated:
        return dedicated.encode()
    secret = os.getenv('POSTGRES_PASSWORD')
    if not secret:
        raise DomainError('dependency_unavailable', '事件游标签名密钥未配置')
    return hmac.new(secret.encode(), b'finance-multiagent/event-cursor/v1', hashlib.sha256).digest()


def encode(channel, aggregate, workspace, user, seq):
    payload = json.dumps([1, channel, str(aggregate), str(workspace), str(user), seq], separators=(',', ':')).encode()
    signed = payload + hmac.new(_key(), payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(signed).decode().rstrip('=')


def decode(token, channel, aggregate, workspace, user):
    try:
        raw = base64.b64decode(token + '=' * (-len(token) % 4), altchars=b'-_', validate=True)
        payload, signature = raw[:-32], raw[-32:]
        if not hmac.compare_digest(signature, hmac.new(_key(), payload, hashlib.sha256).digest()):
            raise ValueError('signature')
        data = json.loads(payload)
        if data[:5] != [1, channel, str(aggregate), str(workspace), str(user)] or len(data) != 6:
            raise ValueError('scope')
        if type(data[5]) is not int or data[5] < 0:
            raise ValueError('sequence')
        return data[5]
    except (ValueError, TypeError, UnicodeError, IndexError):
        raise DomainError('cursor_invalid', '事件游标无效或不属于当前访问范围') from None


def position(token, channel, aggregate, workspace, user, *, earliest, latest):
    if not token:
        return 0
    seq = decode(token, channel, aggregate, workspace, user)
    if seq > latest or (earliest is not None and seq < earliest - 1):
        raise DomainError("cursor_expired", "事件水位已变化，请重新读取当前快照")
    return seq
