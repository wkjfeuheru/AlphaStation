"""Account sessions for network deployments; local mode retains the single-user entry point."""

import hashlib
import hmac
import os
import secrets
from contextvars import ContextVar
from uuid import UUID

from sqlalchemy import text

from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError

actor_id = ContextVar("actor_id", default=None)


def account_mode():
    mode = os.getenv("FMA_AUTH_MODE", "local")
    if mode not in {"local", "account"}:
        raise RuntimeError("FMA_AUTH_MODE must be local or account")
    return mode == "account"


def hash_password(password):
    if not isinstance(password, str) or not 12 <= len(password) <= 512:
        raise DomainError("invalid_argument", "口令须为 12 至 512 个字符")
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600000)
    return f"pbkdf2-sha256:600000:{salt}:{digest.hex()}"


def verify_password(password, encoded):
    try:
        algorithm, rounds, salt, expected = encoded.split(":")
        if algorithm != "pbkdf2-sha256" or rounds != "600000" or not 0 < len(password) <= 512:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(actual.hex(), expected)
    except (AttributeError, TypeError, ValueError):
        return False


def session_key(token):
    return UUID(bytes=hashlib.sha256(token.encode()).digest()[:16])


def csrf(token):
    return hmac.new(token.encode(), b"csrf", hashlib.sha256).hexdigest()


def resolve(token):
    with session_factory()() as s:
        uid = s.scalar(
            text("""SELECT s.user_id FROM sessions s JOIN users u ON u.id=s.user_id
            WHERE s.id=:id AND s.expires_at>now() AND u.status='active'"""),
            {"id": session_key(token)},
        )
    if not uid:
        raise DomainError("unauthenticated", "会话已失效，请登录")
    return uid




