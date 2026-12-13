from types import SimpleNamespace
from uuid import uuid4

from finance_multiagent.application.research import supplemental


def test_direct_emits_event_and_does_not_append(monkeypatch):
    events = []
    plan = SimpleNamespace(source="direct", id=uuid4(), template_snapshot=None, activated_optional_task_keys=[])
    task = SimpleNamespace(id=uuid4())
    called = []
    monkeypatch.setattr(supplemental.plans, "event", lambda _s, _p, kind, fields: events.append((kind, fields)))
    monkeypatch.setattr(supplemental.plans, "append_research", lambda *_: called.append("append"))
    supplemental.apply(
        None,
        plan,
        task,
        [{"kind": "agent", "bundle": "macro_memo", "profile": "industry_analyst", "reason": "宏观"}],
    )
    assert events[0][0] == "skill.supplement_requested"
    assert called == []


def test_workflow_activates_only_declared_optional_tasks(monkeypatch):
    appended = []
    plan = SimpleNamespace(
        source="workflow",
        id=uuid4(),
        template_snapshot={"optional_task_ids": ["macro_memo", "industry_memo"]},
        activated_optional_task_keys=["industry_memo"],
    )
    task = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(supplemental.plans, "event", lambda *_: None)
    monkeypatch.setattr(supplemental.plans, "append_research", lambda _s, _p, body: appended.append(body))
    supplemental.apply(
        None,
        plan,
        task,
        [
            {"bundle": "macro_memo", "reason": "宏观"},
            {"bundle": "unknown_pack", "reason": "非法"},
            {"bundle": "industry_memo", "reason": "已激活"},
        ],
    )
    assert appended == [{"tasks": [{"task_key": "macro_memo"}]}]


def test_illegal_bundle_does_not_create_delegated_task_without_key(monkeypatch):
    appended = []
    plan = SimpleNamespace(source="delegated", id=uuid4(), waiting_reason="completion_unsatisfied")
    task = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(supplemental.plans, "event", lambda *_: None)
    monkeypatch.setattr(supplemental.plans, "append_research", lambda _s, _p, body: appended.append(body))
    supplemental.apply(None, plan, task, [{"reason": "缺 bundle"}])
    assert appended == []
