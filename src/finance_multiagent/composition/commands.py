"""Create the first network administrator from a local container terminal."""
from finance_multiagent.composition.agents import initialize
initialize()
import getpass
import sys

from sqlalchemy import select, text
from finance_multiagent.application.accounts.service import create_user
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.ids import LOCAL_USER_ID


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m finance_multiagent.composition.commands EMAIL")
    password = getpass.getpass("管理员密码: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\r\n")
    with session_factory()() as s:
        s.execute(text("SELECT pg_advisory_xact_lock(6842011)"))
        if s.scalar(select(User.id).where(User.role=="admin", User.id!=LOCAL_USER_ID, User.status=="active")):
            raise SystemExit("已有管理员")
        create_user(s, sys.argv[1], "管理员", password, "admin")
        s.commit()


if __name__ == "__main__":
    main()

