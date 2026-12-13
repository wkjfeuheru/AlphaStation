
from sqlalchemy.exc import IntegrityError

from finance_multiagent.shared.serialization import iso
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.application.accounts.auth import hash_password
from finance_multiagent.shared.errors import require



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

