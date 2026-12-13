"""Verify historical row hashes and transactional rollback on a rehearsal database."""
import json
import os

from alembic import command, op
from alembic.config import Config
from sqlalchemy import create_engine, text

from finance_multiagent.infrastructure.persistence.session import database_url
from verify_s1_migration import snapshot, validate_pending_constraints

TARGET = "0015_release_admission"


class Interrupted(RuntimeError):
    """A controlled interruption after the release table's DDL."""


def main():
    database = os.environ["POSTGRES_DB"]
    if os.getenv("FMA_S1_TEST") != "1" or not (database.startswith("s8_") and database.endswith("_s1_test")):
        raise RuntimeError("Migration requires an isolated S8 verification database")
    engine = create_engine(database_url())
    config = Config("alembic.ini")

    def read(statement):
        with engine.connect() as db:
            return db.scalar(text(statement))

    version_sql = "SELECT version_num FROM alembic_version"
    original = read(version_sql)
    assert original in {"0004_internal_transport", "0014_application_events"}
    columns, before = snapshot(engine)
    execute = op.execute

    def interrupt(statement, *args, **kwargs):
        result = execute(statement, *args, **kwargs)
        if "CREATE TABLE release_admission" in str(statement):
            raise Interrupted()
        return result

    op.execute = interrupt
    try:
        command.upgrade(config, TARGET)
    except Interrupted:
        pass
    else:
        raise AssertionError("Controlled migration interruption never ran")
    finally:
        op.execute = execute

    assert read(version_sql) == original and snapshot(engine, columns)[1] == before
    assert read("SELECT to_regclass('release_admission')") is None
    command.upgrade(config, TARGET)
    assert read(version_sql) == TARGET and snapshot(engine, columns)[1] == before
    assert read("SELECT mode FROM release_admission WHERE singleton") == "open"
    all_columns, migrated = snapshot(engine)
    command.upgrade(config, TARGET)
    assert snapshot(engine, all_columns)[1] == migrated
    with engine.begin() as db:
        constraints_validated = validate_pending_constraints(db)
    print(json.dumps({
        "database": database, "from": original, "to": TARGET,
        "historical_tables": len(before), "historical_hashes_unchanged": True,
        "interruption_rolled_back": True, "repeat_unchanged": True,
        "constraints_validated": constraints_validated,
        "counts": {k: v["rows"] for k, v in before.items() if v["rows"]},
        "historical_tables_fingerprints": before,
    }))


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
