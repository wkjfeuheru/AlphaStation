"""HTTP authentication, CSRF and streaming session checks."""
import asyncio
import hmac
from fastapi import Request
from sqlalchemy import text
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.accounts.auth import account_mode, resolve, csrf, actor_id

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

