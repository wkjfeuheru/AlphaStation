"""Grant the isolated mocked upstream the same way an operator registers a source policy."""
from datetime import timedelta
from sqlalchemy import select

from finance_multiagent.api.knowledge import Policy
from finance_multiagent.db.models import Connector, Plan
from finance_multiagent.provenance import evidence
from finance_multiagent.core.clock import now


def authorize_fixture(session, monkeypatch, plan_id, name, tool):
    connector = session.scalar(select(Connector).where(Connector.name == name))
    assert ".invalid/" in connector.endpoint
    workspace = session.get(Plan, plan_id).workspace_id
    monkeypatch.setenv("FMA_S5_DATA_ENABLED", "1")
    values = Policy(source=name, tool=tool, expected_version=0, valid_until=now()+timedelta(days=1),
                    schema_hash=evidence.schema_hash(connector,tool), basis="isolated regression fixture",
                    read=True, retention="response", retention_days=1)
    evidence.register(session, workspace, connector, tool, values)
