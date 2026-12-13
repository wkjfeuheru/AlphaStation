"""Grant the isolated mocked upstream the same way an operator registers a source policy."""
from datetime import timedelta
from sqlalchemy import select

from finance_multiagent.application.workspaces.knowledge_requests import Policy
from finance_multiagent.infrastructure.persistence.models.models import Connector
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.application.provenance import evidence
from finance_multiagent.shared.clock import now


MARKET_QUERY = {"capabilities": ["data.market"], "read_only": True, "caller_modes": ["direct"]}


def authorize_fixture(session, monkeypatch, plan_id, name, tool, *, tool_contract=None):
    connector = session.scalar(select(Connector).where(Connector.name == name))
    assert ".invalid/" in connector.endpoint
    workspace = session.get(Plan, plan_id).workspace_id
    monkeypatch.setenv("FMA_S5_DATA_ENABLED", "1")
    values = Policy(source=name, tool=tool, tool_contract=tool_contract, expected_version=0, valid_until=now()+timedelta(days=1),
                    schema_hash=evidence.schema_hash(connector,tool), basis="isolated regression fixture",
                    read=True, retention="response", retention_days=1)
    evidence.register(session, workspace, connector, tool, values)
