"""Compare the installed public schema with an independently upgraded P0 DDL reference."""

from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
P0_REVISION = "0006_turn_leases"


def verify_schema(compose, psql, dump):
    # Resolve the target from the application image under test, including pinned historical images.
    target = compose(
        "exec",
        "-T",
        "api",
        "python",
        "-c",
        "from alembic.config import Config; from alembic.script import ScriptDirectory; "
        "print(ScriptDirectory.from_config(Config('alembic.ini')).get_current_head())",
    )
    assert psql("SELECT version_num FROM alembic_version") == target, (
        f"Expected image revision {target}"
    )
    reference = "ref_" + uuid4().hex
    psql("CREATE DATABASE " + reference)
    psql((ROOT / "docs/sql/p0_schema.sql").read_text(encoding="utf-8"), db=reference)
    compose(
        "exec",
        "-T",
        "-e",
        "POSTGRES_DB=" + reference,
        "api",
        "python",
        "-c",
        "import sys; from alembic.config import Config; from alembic import command; "
        "cfg=Config('alembic.ini'); command.stamp(cfg,sys.argv[1]); command.upgrade(cfg,sys.argv[2])",
        P0_REVISION,
        target,
    )
    assert dump(reference) == dump("finance"), (
        "Public schema differs from the upgraded standalone DDL"
    )
    print("Public schema verified at", target, flush=True)
    return reference, target
