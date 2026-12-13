"""Failure injection against real persistence, without changing transaction ownership."""
import asyncio
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, func

pytestmark = pytest.mark.skipif(os.getenv('FMA_S1_TEST') != '1', reason='isolated database required')


def test_last_skill_failure_rolls_back_entire_publication_batch(factory, monkeypatch):
    from finance_multiagent.application.research import skill_bundles as skills
    from finance_multiagent.infrastructure.persistence.models.orchestration import Bundle
    from finance_multiagent.infrastructure.persistence.models.orchestration import Skill
    names = ['transaction_' + uuid4().hex, 'transaction_' + uuid4().hex]
    monkeypatch.setattr(skills, 'CATALOG', {n: ('fixture', ['leader'], [], True, 'fixture') for n in names})

    def files(name):
        if name == names[-1]:
            raise RuntimeError('last bundle failed')
        return {'SKILL.md': b'---\nversion: 1\n---\n# Transaction fixture'}, '1', {}

    monkeypatch.setattr(skills, 'pack_files', files)
    with pytest.raises(RuntimeError, match='last bundle failed'):
        with factory() as session:
            skills.publish(session)
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Bundle).where(Bundle.name.in_(names))) == 0
        assert session.scalar(select(func.count()).select_from(Skill).where(Skill.name.in_(names))) == 0


def test_approval_event_failure_rolls_back_decision_and_pending_action(factory, planned, monkeypatch):
    from finance_multiagent.application.research import root_state as root
    from finance_multiagent.harness.core.contracts import RunContext, RuntimeContext, ToolCall
    from finance_multiagent.harness.tools.registry import ToolSpec
    from finance_multiagent.composition.agents import approvals
    from finance_multiagent.application.operations.tool_approvals import decide
    from finance_multiagent.infrastructure.events import outbox
    from finance_multiagent.infrastructure.persistence.models.tool_approvals import ToolApproval
    from finance_multiagent.infrastructure.persistence.models.delivery import PendingAction
    from finance_multiagent.infrastructure.persistence.models.models import User
    with factory() as session:
        plan = root.locked(session, planned)
        owner = root.claim(session, planned)
        actor_id = UUID(plan.root_spec['initiator_id'])
        context = RuntimeContext(RunContext(str(plan.workspace_id), str(actor_id), str(owner['run_id']),
                                            'rollback:' + str(planned), 'main', allowed_tools={'write'}))
        session.commit()
    result = asyncio.run(approvals(owner).authorize(context,
        ToolSpec('write', 'write', {'type': 'object'}, None, risk='high'),
        ToolCall(id='c', name='write', arguments={'path': 'fixture'}, logical_id='rollback')))
    approval_id = UUID(result.wait_ref.removeprefix('tool-approval:'))

    def unavailable(*args, **kwargs):
        raise RuntimeError('outbox unavailable')

    monkeypatch.setattr(outbox, 'enqueue', unavailable)
    with pytest.raises(RuntimeError, match='outbox unavailable'):
        with factory() as session:
            decide(session, approval_id, session.get(User, actor_id), approved=True, expected_version=1)
            session.commit()
    with factory() as session:
        row = session.get(ToolApproval, approval_id)
        pending = session.get(PendingAction, approval_id)
        assert (row.status, row.version, row.decided_at) == ('pending', 1, None)
        assert (pending.status, pending.version) == ('pending', 1)


def test_modeling_upgrade_keeps_old_pins_and_idempotent_current_version(factory, monkeypatch):
    from finance_multiagent.application.research import skill_bundles as skills
    from finance_multiagent.infrastructure.persistence.models.orchestration import Bundle

    name = "financial_modeling"
    current_files, version, header = skills.pack_files(name)
    assert version == "1.3.2"
    legacy = dict(current_files)
    legacy["SKILL.md"] = legacy["SKILL.md"].replace(b"version: 1.3.2", b"version: 1.3.1")
    legacy["SKILL.md"] = legacy["SKILL.md"].replace(
        "通过当前工具面或 `tool_search` 自动加载授权工具并取得参数 Schema".encode(),
        "通过当前工具面或 `tool_search` / `tool_load` 取得授权工具及参数 Schema".encode())
    monkeypatch.setattr(skills, "CATALOG", {name: skills.CATALOG[name]})
    monkeypatch.setattr(skills, "RETIRED_ROLE_PACKS", set())
    with factory() as session:
        monkeypatch.setattr(skills, "pack_files", lambda _: (legacy, "1.3.1", header))
        skills.publish(session)
        old = skills.resolve(session, name)[1].fingerprint
        assert old == "sha256:e3266316c3b659816ea08cff5fb58f63c2fc219bd35294d79b4e9a20a0e1228b"
        monkeypatch.setattr(skills, "pack_files", lambda _: (current_files, version, header))
        skills.publish(session)
        skills.publish(session)
        new = skills.resolve(session, name, version=version)[1]
        assert skills.resolve(session, name)[1].id == new.id and new.fingerprint != old
        archived = skills.resolve(session, name, fingerprint=old)[1]
        assert archived.version == "1.3.1" and archived.status == "archived"
        assert skills.read_file(archived, "SKILL.md") == legacy["SKILL.md"]
        assert skills.read_file(new, "SKILL.md") == current_files["SKILL.md"]
        assert session.scalar(select(func.count()).select_from(Bundle).where(
            Bundle.name == name, Bundle.status == "current")) == 1
