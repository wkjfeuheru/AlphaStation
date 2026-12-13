import os
from uuid import uuid4

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.skipif(os.getenv('FMA_S1_TEST') != '1', reason='isolated database required')


def test_migration_blocks_dependencies_then_preserves_history_and_is_repeatable(factory, planned, monkeypatch):
    from finance_multiagent.application.sources.migration import inventory
    from finance_multiagent.application.sources.migration import apply
    from finance_multiagent.application.sources.migration import fingerprints
    from finance_multiagent.shared.errors import DomainError
    monkeypatch.setenv('FMA_RELEASE_CONTROL', '1')
    with factory() as s:
        connector = uuid4()
        s.execute(text("INSERT INTO connectors(id,name,display_name,kind,transport,endpoint,created_by) VALUES (:id,'financekb','old','mcp','streamable_http','http://fixture.invalid/mcp','test')"), {'id': connector})
        s.execute(text("UPDATE plans SET root_spec = jsonb_set(coalesce(root_spec,'{}'),'{old_tool}','\"financekb::search_research\"') WHERE id=:id"), {'id': planned})
        assert inventory(s)['affected_plans']
        with pytest.raises(DomainError):
            apply(s)
        s.execute(text("UPDATE release_admission SET mode='sealed' WHERE singleton"))
        with pytest.raises(DomainError) as blocked:
            apply(s)
        assert str(planned) in blocked.value.details['affected_plans']
        s.execute(text("UPDATE plans SET root_spec=root_spec - 'old_tool' WHERE id=:id"), {'id': planned})
        from finance_multiagent.application.research import root_state as root_execution
        s.execute(text("UPDATE release_admission SET mode='open' WHERE singleton"))
        owner = root_execution.claim(s, planned)
        root_execution.begin_call(s, owner, 'retired-unknown', 'fuyao::get_quote', {})
        s.execute(text("UPDATE tool_invocations SET status='unknown' WHERE plan_id=:id"), {'id': planned})
        s.execute(text("UPDATE release_admission SET mode='sealed' WHERE singleton"))
        assert inventory(s)['unresolved_calls']
        with pytest.raises(DomainError) as unknown:
            apply(s)
        assert unknown.value.details['unresolved_calls']
        s.rollback()
        s.execute(text("INSERT INTO connectors(id,name,display_name,kind,transport,endpoint,created_by) VALUES (:id,'financekb','old','mcp','streamable_http','http://fixture.invalid/mcp','test')"), {'id': connector})
        s.execute(text("UPDATE release_admission SET mode='sealed' WHERE singleton"))
        before = fingerprints(s)
        result = apply(s)
        assert result['removed'] == ['financekb']
        assert before == fingerprints(s)
        assert apply(s)['removed'] == []
        s.commit()
        assert apply(s)['removed'] == []
        s.rollback()
        assert s.scalar(text('SELECT count(*) FROM plans WHERE id=:id'), {'id': planned}) == 1
        s.execute(text("UPDATE release_admission SET mode='open' WHERE singleton"))
        s.commit()
