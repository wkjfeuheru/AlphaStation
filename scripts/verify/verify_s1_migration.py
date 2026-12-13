"""Run inside the isolated test container against a restored or fixture database.

Hashes only: no row contents or credentials appear in the report. This script
deliberately injects a migration failure before the normal upgrade.
"""
import hashlib
import json
import os
from alembic import command, op
from alembic.config import Config
from sqlalchemy import create_engine, text
from finance_multiagent.infrastructure.persistence.session import database_url


def snapshot(engine, columns=None):
    with engine.connect() as db:
        if columns is None:
            columns = {}
            for table, column in db.execute(text("""SELECT table_name,column_name FROM information_schema.columns
                WHERE table_schema='public' AND table_name<>'alembic_version' ORDER BY table_name,ordinal_position""")):
                columns.setdefault(table, []).append(column)
        # Preserve the historical Python JSON representation and bytewise sort order.
        # The temporary sorter lives only in this rehearsal transaction.
        db.execute(text('CREATE TEMP TABLE fma_s1_snapshot_rows (value text COLLATE "C") ON COMMIT DROP'))
        report = {}
        for table, names in columns.items():
            quote = engine.dialect.identifier_preparer.quote
            projection = ','.join(quote(n) for n in names)
            stmt = text(f'SELECT row_to_json(t)::text FROM (SELECT {projection} FROM public.{quote(table)}) t')
            db.execute(text("TRUNCATE pg_temp.fma_s1_snapshot_rows"))
            with db.execute(stmt.execution_options(yield_per=128)) as rows:
                for batch in rows.scalars().partitions(128):
                    with db.connection.driver_connection.cursor() as cursor:
                        with cursor.copy("COPY pg_temp.fma_s1_snapshot_rows (value) FROM STDIN") as sink:
                            for raw in batch:
                                value = json.dumps(json.loads(raw), sort_keys=True, ensure_ascii=False)
                                sink.write_row((value,))
            digest, count = hashlib.sha256(), 0
            ordered = text("SELECT value FROM pg_temp.fma_s1_snapshot_rows ORDER BY value")
            with db.execute(ordered.execution_options(yield_per=128)) as rows:
                for value in rows.scalars():
                    if count:
                        digest.update(b'\n')
                    digest.update(value.encode("utf-8"))
                    count += 1
            report[table] = {'rows': count, 'sha256': digest.hexdigest()}
        return columns, report


def validate_pending_constraints(db):
    constraints = db.execute(text("""
        SELECT c.conrelid::regclass::text,c.conname
        FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace
        WHERE n.nspname='public' AND NOT c.convalidated ORDER BY 1,2
    """)).all()
    quote = db.dialect.identifier_preparer.quote
    for table, name in constraints:
        db.execute(text(f'ALTER TABLE {quote(table)} VALIDATE CONSTRAINT {quote(name)}'))
    return len(constraints)


def main(*, emit=True):
    if os.getenv('FMA_S1_TEST') != '1' or not os.environ['POSTGRES_DB'].endswith('_s1_test'):
        raise RuntimeError('Only an explicitly isolated S1 test database may be migrated')
    engine = create_engine(database_url())
    with engine.connect() as db:
        before_version = db.scalar(text('SELECT version_num FROM alembic_version'))
    columns, before = snapshot(engine)
    config = Config('alembic.ini')
    execute = op.execute
    def fail_at_scope(sql, *args, **kwargs):
        if 'assign_task_run_plan' in str(sql):
            raise RuntimeError('S1 controlled migration interruption')
        return execute(sql, *args, **kwargs)
    op.execute = fail_at_scope
    interrupted = False
    try:
        command.upgrade(config, 'head')
    except RuntimeError as error:
        if str(error) != 'S1 controlled migration interruption':
            raise
        interrupted = True
    finally:
        op.execute = execute
    if not interrupted:
        raise RuntimeError('Fixture must precede S1 migrations to verify interruption')
    with engine.connect() as db:
        after_failure_version = db.scalar(text('SELECT version_num FROM alembic_version'))
    _, after_failure = snapshot(engine, columns)
    assert before_version == after_failure_version and before == after_failure, 'Migration did not roll back atomically'
    command.upgrade(config, 'head')
    _, after = snapshot(engine, columns)
    assert before == after, 'An existing column or row changed during additive migration'
    command.upgrade(config, 'head')
    _, repeated = snapshot(engine, columns)
    assert after == repeated, 'Repeated migration changed historical data'
    with engine.begin() as db:
        constraints_validated = validate_pending_constraints(db)
        version = db.scalar(text('SELECT version_num FROM alembic_version'))
        assert db.scalar(text('SELECT count(*) FROM plans WHERE runtime_version<>1 OR execution_status IS NOT NULL')) == 0
    report = {'before_version': before_version, 'after_version': version,
        'interruption_rolled_back': True, 'repeat_upgrade_unchanged': True,
        'historical_columns_unchanged': True, 'constraints_validated': constraints_validated,
        'tables': after}
    if emit:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


if __name__ == '__main__':
    main()
