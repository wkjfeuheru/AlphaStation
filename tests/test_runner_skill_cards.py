from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from finance_multiagent.db.orchestration import Bundle, Skill
from finance_multiagent.services.runner import skill_cards


def test_skill_registry_has_no_version_column():
    assert "version" not in Skill.__table__.c
    assert "version" in Bundle.__table__.c


def test_skill_cards_read_current_bundle_version():
    bundle_id = uuid4()
    skill = SimpleNamespace(name="macro_research", current_bundle_id=bundle_id, status="enabled")
    bundle = SimpleNamespace(id=bundle_id, version="1.0.1")
    session = Mock()
    session.scalars.return_value = [skill]
    session.get.side_effect = lambda model, ident: bundle if model is Bundle and ident == bundle_id else None

    assert skill_cards(session) == [{"name": "macro_research", "version": "1.0.1"}]
    session.get.assert_called_once_with(Bundle, bundle_id)


def test_skill_cards_tolerate_missing_bundle():
    skill = SimpleNamespace(name="orphan", current_bundle_id=uuid4(), status="enabled")
    session = Mock()
    session.scalars.return_value = [skill]
    session.get.return_value = None

    assert skill_cards(session) == [{"name": "orphan", "version": None}]

def test_discovery_uses_selected_template_for_optional_nodes(monkeypatch):
    import json
    from unittest.mock import MagicMock
    from finance_multiagent.knowledge import research

    session = MagicMock()
    row = SimpleNamespace(name="report_comment", kind="delivery", description="报告", references=[],
                          allowed_profiles=["leader"], workflow_name="report_comment", current_bundle_id=uuid4())
    session.scalars.return_value = [row]
    frozen = SimpleNamespace(parsed={"optional_task_ids": ["older_optional"]})
    session.scalar.return_value = frozen
    factory = MagicMock()
    factory.return_value.__enter__.return_value = session
    monkeypatch.setattr(research, "session_factory", lambda: factory)
    tool = research.discovery({"name": "report_comment", "fingerprint": "sha256:selected"})
    card, = json.loads(tool.invoke({}))
    assert card["optional_task_keys"] == ["older_optional"]
    assert card["allowed_profiles"] == ["leader"]
    assert "sha256:selected" in session.scalar.call_args.args[0].compile().params.values()
