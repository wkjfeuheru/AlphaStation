from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest
from sqlalchemy import JSON, MetaData, create_engine, event
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session

from finance_multiagent.application.delivery import requests as delivery
from finance_multiagent.application.operations import settings
from finance_multiagent.infrastructure.persistence.models import delivery as db
from finance_multiagent.infrastructure.persistence.models.models import CostLedger
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.models.models import User
from finance_multiagent.infrastructure.persistence.models.models import Workspace


@pytest.fixture
def database():
    # Exercise real SQL and ORM loading locally; PostgreSQL-only storage types
    # are represented as JSON in these query/read-model tests.
    engine = create_engine('sqlite://')
    metadata = MetaData()
    tables = {}
    for model in (User, Workspace, CostLedger, Plan, db.ResultVersion, db.ReviewRun, db.DeliveryRecord):
        table = model.__table__.to_metadata(metadata)
        for column in table.columns:
            if isinstance(column.type, (ARRAY, JSONB)):
                column.type = JSON()
            if not column.primary_key:
                column.nullable = True
            column.default = column.server_default = None
        tables[model] = table
    metadata.create_all(engine)
    with Session(engine) as session:
        def insert(model, **values):
            values.setdefault('id', uuid4())
            session.execute(tables[model].insert().values(**values))
            return values['id']
        yield session, insert, engine
    engine.dispose()


def test_cost_aggregates_in_sql_without_loading_ledger_entities(database, monkeypatch):
    session, insert, engine = database
    owner = NS(id=uuid4(), role='member')
    workspace = insert(Workspace, owner_id=owner.id)
    other = insert(Workspace, owner_id=uuid4())
    stamp = datetime(2026, 1, 2, tzinfo=timezone.utc)
    for ws, tier, cost in [(workspace, 'standard', '1.10'), (workspace, 'standard', '2.20'),
                           (workspace, 'fast', '.30'), (other, 'fast', '100')]:
        insert(CostLedger, workspace_id=ws, model_tier=tier, cost_cny=Decimal(cost),
               prompt_tokens=10, completion_tokens=5, created_at=stamp)
    session.commit()
    monkeypatch.setattr(settings, 'current_user', lambda _: owner)
    monkeypatch.setattr(settings, 'unknown_summary', lambda *_: {'cost_cny': 0, 'count': 0})
    loaded = []
    event.listen(session, 'loaded_as_persistent', lambda s, obj: loaded.append(obj))
    result = settings.cost(session=session, start='2026-01-01', end='2026-02-01')
    assert {g['key']: g['cost_cny'] for g in result['groups']} == {'standard': '3.300000', 'fast': '0.300000'}
    assert result['total'] == {'prompt_tokens': 30, 'completion_tokens': 15, 'cost_cny': '3.600000', 'model_calls': 3}
    assert not any(isinstance(row, CostLedger) for row in loaded)


def test_cost_page_totals_cover_all_groups(database, monkeypatch):
    session, insert, _ = database
    owner = NS(id=uuid4(), role='member')
    ws = insert(Workspace, owner_id=owner.id)
    for tier in ('fast', 'standard', 'strong'):
        insert(CostLedger, workspace_id=ws, model_tier=tier, cost_cny=Decimal('1'),
               prompt_tokens=10, completion_tokens=0, created_at=datetime(2026, 1, 2))
    session.commit()
    monkeypatch.setattr(settings, 'current_user', lambda _: owner)
    monkeypatch.setattr(settings, 'unknown_summary', lambda *_: {'cost_cny': 0, 'count': 0})
    first = settings.cost(session=session, start='2026-01-01', end='2026-02-01', limit=2)
    second = settings.cost(session=session, start='2026-01-01', end='2026-02-01', limit=2, cursor=first['next_cursor'])
    assert [g['key'] for g in first['groups'] + second['groups']] == ['fast', 'standard', 'strong']
    assert first['total']['cost_cny'] == second['total']['cost_cny'] == '3.000000'
    assert second['next_cursor'] is None


@pytest.mark.parametrize('size', [1, 10])
def test_result_list_query_count_does_not_grow_per_result(database, monkeypatch, size):
    session, insert, engine = database
    owner = NS(id=uuid4(), role='member')
    ws = insert(Workspace, owner_id=owner.id)
    for index in range(size):
        plan = insert(Plan, title=f'Plan {index}')
        result = insert(db.ResultVersion, plan_id=plan, workspace_id=ws, logical_id=uuid4(), version=1,
                        body={'kind': 'report'}, affected_sections=[], created_at=datetime(2026, 1, 2))
        insert(db.ReviewRun, result_version_id=result, status='passed')
        insert(db.DeliveryRecord, result_version_id=result, purpose='internal_research', status='complete', required=[])
    session.commit()
    monkeypatch.setattr(delivery, 'current_user', lambda _: owner)
    queries = []
    event.listen(engine, 'before_cursor_execute', lambda conn, cursor, stmt, *args: queries.append(stmt))
    result = delivery.listing(s=session)
    assert len(result['items']) == size
    assert {r['title'] for r in result['items']} == {f'Plan {i}' for i in range(size)}
    assert all(r['review_status'] == 'passed' and r['delivery_records'][0]['status'] == 'complete' for r in result['items'])
    assert len(queries) <= 4
