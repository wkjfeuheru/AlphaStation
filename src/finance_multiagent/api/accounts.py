import os
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from .deps import db_session
from .present import iso
from ..db.models import User
from ..core.domain import DomainError
from ..core.ids import LOCAL_USER_ID, encode_id, new_uuid
from ..core.infra import redis_client
from ..governance.access import current_user, parse_id
from ..governance.auth import account_mode, csrf, hash_password, session_key, verify_password
from ..core.clock import now
from ..runtime.tasks.task_graph import require

router = APIRouter(prefix="/api/v1")
DB = Depends(db_session)


def public(user):
    return {
        "id": encode_id("us", user.id),
        "email": user.email,
        "display_name": user.display_name,
        "role": user.role,
        "status": user.status,
        "last_login_at": iso(user.last_login_at),
    }


def admin(s):
    require(current_user(s).role == "admin", "forbidden", "需要管理员权限")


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
    from .planning import paginate

    q = select(User)
    if account_mode():
        q = q.where(User.id != LOCAL_USER_ID)
    else:
        q = q.where(User.id == LOCAL_USER_ID)
    return paginate(s, q, User.id, cursor, limit, public)


def create_user(s, email, name, password, role):
    require(
        isinstance(email, str)
        and "@" in email
        and len(email) <= 320
        and isinstance(name, str)
        and name.strip()
        and role in ("member", "approver", "admin"),
        "invalid_argument",
        "账号、显示名或角色无效",
    )
    user = User(
        id=new_uuid(),
        email=email.strip().lower(),
        display_name=name.strip(),
        password_hash=hash_password(password),
        role=role,
        status="active",
    )
    s.add(user)
    try:
        s.flush()
    except IntegrityError as exc:
        s.rollback()
        raise DomainError("conflict", "账号已存在") from exc
    return user


@router.post("/members", status_code=201)
def add_member(body: dict, response: Response, s=DB):
    require(account_mode(), "not_implemented", "本地模式仅支持单用户")
    admin(s)
    password = body.get("password") or secrets.token_urlsafe(20)
    payload = public(create_user(s, body.get("email"), body.get("display_name"), password, body.get("role")))
    from ..governance.audit import record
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
    from ..governance.audit import record
    record(s,workspace_id=None,actor=current_user(s),action="member.update",target_type="user",
           target_id=user.id,detail=body,request_id=None)
    s.commit()
    return public(user)
