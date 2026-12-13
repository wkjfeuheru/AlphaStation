from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, select
from sqlalchemy.orm import Session


@pytest.mark.parametrize('statuses', [['received'], ['applied'], ['received', 'applied']])
def test_supplements_preserve_task_observations(monkeypatch, statuses):
    from finance_multiagent.application.research import orchestration as runtime
    task = NS(id=uuid4(), current_task_run_id=None, kind='tool', status='READY',
              task_version=3, waiting_reason=None, brief={}, last_error=None)
    monkeypatch.setattr(runtime.graph, 'rows', lambda *_: {'lookup': task})
    monkeypatch.setattr(runtime.graph, 'definitions', lambda *_: {'lookup': NS(depends_on=[])})
    supplements = [NS(id=uuid4(), status=s, content=s, file_refs=[]) for s in statuses]
    session = Mock()
    session.scalars.side_effect = [supplements, [], []]
    result = runtime.observations(session, NS(id=uuid4()))
    assert [(t['key'], t['status'], t['version']) for t in result['tasks']] == [('lookup', 'READY', 3)]
    assert [s['content'] for s in result['supplements']] == [s for s in statuses if s == 'received']
    assert [s['content'] for s in result['applied_supplements']] == [s for s in statuses if s == 'applied']


def test_memory_worker_can_claim_pending_job(monkeypatch):
    from finance_multiagent.application.research import memory as research_memory
    from finance_multiagent.application.operations import release as release_control
    monkeypatch.setattr(release_control, 'permit_work', lambda _: True)
    session = Mock()
    job = NS(status='pending', attempts=0, lease_until=None)
    session.scalar.return_value = job
    assert research_memory.claim_job(session) is job
    assert job.status == 'running' and job.attempts == 1 and job.lease_until is not None


@pytest.mark.parametrize('database_error', [False, True])
def test_outbox_failure_rolls_back_handler_and_keeps_retry_transaction_usable(monkeypatch, database_error):
    from finance_multiagent.infrastructure.events import outbox
    engine = create_engine('sqlite://')
    receipt = Table('receipt', MetaData(), Column('id', Integer, primary_key=True))
    receipt.create(engine)
    row = NS(status='pending', attempts=0, sent_at=None)
    def handler(session, _):
        session.execute(receipt.insert().values(id=1))
        if database_error:
            session.execute(receipt.insert().values(id=1))
        raise RuntimeError('after receipt, before processing completes')
    monkeypatch.setattr(outbox, '_handle', handler)
    with Session(engine) as session:
        assert outbox.deliver(session, row) is False
        session.commit()
        assert list(session.scalars(select(receipt.c.id))) == []
        assert row.attempts == 1 and row.status == 'pending'
        monkeypatch.setattr(outbox, '_handle', lambda s, _: s.execute(receipt.insert().values(id=1)))
        assert outbox.deliver(session, row) is True
        session.commit()
        assert list(session.scalars(select(receipt.c.id))) == [1]
    engine.dispose()


def test_nested_commit_does_not_publish_uncommitted_outbox(monkeypatch):
    from finance_multiagent.infrastructure.events import outbox
    from finance_multiagent.infrastructure.persistence import session as sessions
    engine = create_engine('sqlite://')
    delivered = []
    monkeypatch.setattr(sessions, 'session_factory', lambda: lambda: Session(engine))
    monkeypatch.setattr(outbox, 'deliver_ids', lambda s, ids: delivered.extend(ids))
    with Session(engine) as session:
        session.begin()
        session.info['outbox_ids'] = ['outer']
        with session.begin_nested():
            pass
        assert delivered == []
        session.commit()
        assert delivered == ['outer']
    engine.dispose()


def test_checkpoint_with_revoked_paraphrase_is_not_restored(monkeypatch):
    from finance_multiagent.application.conversations import runner
    from finance_multiagent.application.provenance import evidence
    from finance_multiagent.harness.core.messages import AIMessage
    previous = NS(seq=1, id=uuid4(), lease_token=None, checkpoint_id='old')
    turn = NS(seq=2, thread_id=uuid4(), workspace_id=uuid4())
    session = Mock()
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    turns = iter([[previous], []])
    session.scalars.side_effect = lambda stmt: ([uuid4()] if stmt.column_descriptions[0]['entity'] is ProvenanceRecord else ([] if stmt.column_descriptions[0]['entity'].__name__ == 'WorkspaceToolCall' else next(turns)))
    seen = []
    def redactor(s, value, **kwargs):
        seen.append((value, kwargs))
        return {'availability': 'restricted'}
    monkeypatch.setattr(evidence, 'redact_result', redactor)
    state = {'channel_values': {'messages': [AIMessage(content='无引用的撤权来源摘要')]}}
    history = runner.committed_history(session, turn, lambda _: state)
    assert history == []
    assert seen[0][1]['dependencies']
    assert seen[0][0]['messages'][0]['content'] == '无引用的撤权来源摘要'
