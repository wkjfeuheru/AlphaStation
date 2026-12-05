"""Account sessions for network deployments; local mode retains the single-user entry point."""

import asyncio
import hashlib
import hmac
import os
import secrets
from contextvars import ContextVar
from uuid import UUID

from fastapi import Request
from sqlalchemy import text

from ..db.session import session_factory
from ..core.domain import DomainError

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


async def session_stream(request, source):
    import time
    from contextlib import aclosing
    token = request.cookies.get("fp_session")
    deadline = time.monotonic()
    async with aclosing(source):
        async for frame in source:
            if token and account_mode() and time.monotonic() >= deadline:
                try:
                    await asyncio.to_thread(resolve, token)
                except DomainError:
                    yield "event: session.expired\ndata: {}\n\n"
                    return
                deadline = time.monotonic() + 2
            yield frame


async def authenticate(request: Request):
    if not account_mode() or request.scope["route"].path in {"/healthz", "/readyz", "/api/v1/auth/login"}:
        yield
        return
    token = request.cookies.get("fp_session", "")
    if not token or len(token) > 128:
        raise DomainError("unauthenticated", "请登录")
    uid = await asyncio.to_thread(resolve, token)
    if request.method not in {"GET", "HEAD", "OPTIONS"} and not hmac.compare_digest(
        request.headers.get("x-csrf-token", "").encode(), csrf(token).encode()
    ):
        raise DomainError("forbidden", "写入请求缺少有效的 CSRF 令牌")
    pattern = request.scope["route"].path
    method = request.method
    privileged = pattern == "/api/v1/audit-logs" or (
        method not in {"GET", "HEAD"}
        and (
            pattern.startswith("/api/v1/connectors")
            or pattern.startswith("/api/v1/skills")
            or (pattern.startswith("/api/v1/files/") and method == "DELETE")
        )
    )
    if privileged:

        def role():
            with session_factory()() as s:
                return s.scalar(text("SELECT role FROM users WHERE id=:uid"), {"uid": uid})

        if await asyncio.to_thread(role) != "admin":
            raise DomainError("forbidden", "需要管理员权限")
    marker = actor_id.set(uid)
    try:
        yield
    finally:
        actor_id.reset(marker)
