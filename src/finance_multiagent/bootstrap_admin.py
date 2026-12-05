"""Create the first network administrator from a local container terminal."""
import getpass
import sys

from sqlalchemy import select, text
from .api.accounts import create_user
from .db.models import User
from .db.session import session_factory
from .core.ids import LOCAL_USER_ID


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m finance_multiagent.bootstrap_admin EMAIL")
    password = getpass.getpass("管理员密码: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\r\n")
    with session_factory()() as s:
        s.execute(text("SELECT pg_advisory_xact_lock(6842011)"))
        if s.scalar(select(User.id).where(User.role=="admin", User.id!=LOCAL_USER_ID, User.status=="active")):
            raise SystemExit("已有管理员")
        create_user(s, sys.argv[1], "管理员", password, "admin")
        s.commit()


if __name__ == "__main__":
    main()

