import os
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select, text

from finance_multiagent.application.api.deps import db_session
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.shared.ids import LOCAL_USER_ID
from finance_multiagent.infrastructure.cache.redis import redis_client
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.access import parse_id
from finance_multiagent.application.accounts.auth import account_mode
from finance_multiagent.application.accounts.auth import csrf
from finance_multiagent.application.accounts.auth import session_key
from finance_multiagent.application.accounts.auth import verify_password
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import require

router = APIRouter(prefix="/api/v1")
DB = Depends(db_session)


from finance_multiagent.application.accounts.service import public


from finance_multiagent.application.accounts.service import admin


@router.post("/auth/login")
def login(body: dict, request: Request, response: Response, s=DB):
    require(account_mode(), "not_implemented", "本地模式无需登录")
    email, password = body.get("email"), body.get("password")
    require(isinstance(email, str) and isinstance(password, str), "invalid_argument", "需要邮箱和密码")
    import hashlib

    key = "login:" + hashlib.sha256(email.strip().lower().encode()).hexdigest()
    with redis_client() as client:
        attempts = client.eval(
            "local n=redis.call('incr',KEYS[1]); if n==1 then redis.call('expire',KEYS[1],300) end; return n",
            1,
            key,
        )
        require(attempts <= 12, "rate_limited", "登录请求过于频繁")
        user = s.scalar(select(User).where(User.email == email.strip().lower()).with_for_update())
        require(
            user
            and user.id != LOCAL_USER_ID
            and user.status == "active"
            and verify_password(password, user.password_hash),
            "unauthenticated",
            "邮箱或密码不正确",
        )
        client.delete(key)
    token = secrets.token_urlsafe(32)
    s.execute(
        text("INSERT INTO sessions(id,user_id,expires_at) VALUES (:id,:uid,:until)"),
        {"id": session_key(token), "uid": user.id, "until": now() + timedelta(hours=12)},
    )
    user.last_login_at = now()
    s.commit()
    response.set_cookie(
        "fp_session",
        token,
        max_age=43200,
        httponly=True,
        samesite="lax",
        secure=os.getenv("FMA_COOKIE_SECURE", "true").lower() != "false",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return {"user": public(user), "csrf_token": csrf(token)}


@router.get("/auth/me")
def me(request: Request, response: Response, s=DB):
    user = public(current_user(s))
    response.headers["Cache-Control"] = "no-store"
    return {
        **user,
        "user": user,
        "auth_mode": "local",
        "account_enabled": account_mode(),
        "csrf_token": csrf(request.cookies["fp_session"]) if account_mode() else None,
    }


@router.post("/auth/logout", status_code=204)
def logout(request: Request, s=DB):
    if account_mode():
        s.execute(text("DELETE FROM sessions WHERE id=:id"), {"id": session_key(request.cookies["fp_session"])})
        s.commit()
    response = Response(status_code=204)
    response.delete_cookie("fp_session", path="/")
    return response


@router.get("/members")
def members(cursor: str | None = None, limit: int = 50, s=DB):
    from finance_multiagent.infrastructure.persistence.pagination import paginate

    q = select(User)
    if account_mode():
        q = q.where(User.id != LOCAL_USER_ID)
    else:
        q = q.where(User.id == LOCAL_USER_ID)
    return paginate(s, q, User.id, cursor, limit, public)


from finance_multiagent.application.accounts.service import create_user


@router.post("/members", status_code=201)
def add_member(body: dict, response: Response, s=DB):
    require(account_mode(), "not_implemented", "本地模式仅支持单用户")
    admin(s)
    password = body.get("password") or secrets.token_urlsafe(20)
    payload = public(create_user(s, body.get("email"), body.get("display_name"), password, body.get("role")))
    from finance_multiagent.application.operations.audit import record
    record(s,workspace_id=None,actor=current_user(s),action="member.create",target_type="user",
           target_id=parse_id("us",payload["id"]),detail={"role":payload["role"]},request_id=None)
    s.commit()
    response.headers["Cache-Control"] = "no-store"
    if not body.get("password"):
        payload["initial_password"] = password
    return payload


@router.patch("/members/{public_id}")
def change_member(public_id: str, body: dict, s=DB):
    require(account_mode(), "not_implemented", "本地模式仅支持单用户")
    admin(s)
    ident = parse_id("us", public_id)
    require(ident not in {LOCAL_USER_ID, current_user(s).id}, "forbidden", "不能修改本地身份或自己的权限")
    user = s.get(User, ident, with_for_update=True)
    require(user, "not_found", "用户不存在")
    require(
        body
        and set(body) <= {"role", "status"}
        and body.get("role", user.role) in ("member", "approver", "admin")
        and body.get("status", user.status) in ("active", "disabled"),
        "validation_failed",
        "角色或状态无效",
    )
    for k, v in body.items():
        setattr(user, k, v)
    s.execute(text("DELETE FROM sessions WHERE user_id=:uid"), {"uid": user.id})
    from finance_multiagent.application.operations.audit import record
    record(s,workspace_id=None,actor=current_user(s),action="member.update",target_type="user",
           target_id=user.id,detail=body,request_id=None)
    s.commit()
    return public(user)
