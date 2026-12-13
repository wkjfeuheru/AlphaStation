"""Exercise one Alembic revision on an isolated copy, including a failure after DDL."""

import os
from unittest.mock import patch

from alembic import command, op
from alembic.config import Config
from sqlalchemy import create_engine, text

from finance_multiagent.infrastructure.persistence.session import database_url
from verify_s1_migration import snapshot


class InterruptedMigration(RuntimeError):
    pass


def rehearse(
    previous,
    target,
    *,
    trigger,
    tables,
    copy_prefix=None,
    before_check=None,
    verify=None,
):
    database = os.getenv("POSTGRES_DB", "")
    isolated_name = (
        database.startswith(copy_prefix)
        if copy_prefix
        else database.endswith("_s1_test")
    )
    if os.getenv("FMA_S1_TEST") != "1" or not isolated_name:
        raise RuntimeError("Use an isolated migration rehearsal database")
    engine = create_engine(database_url())
    config = Config("alembic.ini")

    def scalar(sql, **params):
        with engine.connect() as db:
            return db.scalar(text(sql), params)

    version = "SELECT version_num FROM alembic_version"
    assert scalar(version) == previous, f"Expected starting revision {previous}"
    historical, before = snapshot(engine)
    checkpoint = before_check(scalar) if before_check else None
    execute = op.execute

    def interrupt(statement, *args, **kwargs):
        result = execute(statement, *args, **kwargs)
        if trigger in str(statement):
            raise InterruptedMigration(target)
        return result

    with patch.object(op, "execute", interrupt):
        try:
            command.upgrade(config, target)
        except InterruptedMigration:
            pass
        else:
            raise AssertionError(f"Fault injection missed {trigger}")
    assert scalar(version) == previous and snapshot(engine, historical)[1] == before
    for table in tables:
        assert scalar("SELECT to_regclass(:name)", name=table) is None, table

    command.upgrade(config, target)
    assert scalar(version) == target and snapshot(engine, historical)[1] == before
    for table in tables:
        assert scalar("SELECT to_regclass(:name)", name=table) is not None, table
    details = verify(scalar, before, checkpoint) if verify else {}
    columns, upgraded = snapshot(engine)
    command.upgrade(config, target)
    assert scalar(version) == target and snapshot(engine, columns)[1] == upgraded
    return {
        "database": database,
        "from": previous,
        "to": target,
        "tables": before,
        "history_unchanged": True,
        "failure_rolled_back": True,
        "repeat_upgrade_unchanged": True,
        **details,
    }
