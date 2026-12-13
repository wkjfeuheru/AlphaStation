"""Opt-in real Iwencai calls through the application authorization/evidence path."""
import json
import os
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

pytestmark = pytest.mark.skipif(os.getenv("FMA_IWENCAI_LIVE") != "1",
                                reason="explicit live Iwencai credentials and isolated storage required")


def test_live_iwencai_permissions_and_persisted_evidence(factory, planned, monkeypatch):
    from finance_multiagent.application.sources.service import SourceService
    from finance_multiagent.application.workspaces.knowledge_requests import Policy
    from finance_multiagent.application.provenance import evidence
    from finance_multiagent.infrastructure.persistence.models.models import Connector, Plan
    from finance_multiagent.infrastructure.persistence.models.knowledge import EvidenceItem
    from finance_multiagent.shared.clock import now
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.shared.ids import decode_id

    monkeypatch.setenv("FMA_S5_DATA_ENABLED", "1")
    service = SourceService()
    requested = []
    upstream = service._upstream

    def counted(connector, tool, arguments):
        requested.append(tool)
        return upstream(connector, tool, arguments)

    monkeypatch.setattr(service, "_upstream", counted)
    report = {"synthetic": False, "calls": []}
    with factory() as session:
        workspace = session.get(Plan, planned).workspace_id
        connector = session.scalar(select(Connector).where(Connector.name == "iwencai"))
        if connector is None:
            connector = Connector(id=uuid4(), name="iwencai", display_name="Live acceptance",
                                  kind="mcp", transport="streamable_http", created_by="test",
                                  created_at=now(), updated_at=now())
            session.add(connector)
        connector.endpoint = os.environ["FMA_IWENCAI_MCP_URL"]
        connector.auth_ref = "env:FMA_IWENCAI_MCP_TOKEN"
        connector.headers_json = {"auth_type": "bearer"}
        connector.is_builtin = True
        connector.enabled = True
        connector.discovered_tools = []
        connector.enabled_tools = []
        session.flush()
        report["discovered_tools"] = service.handshake(session, connector)["tools_discovered"]
        assert report["discovered_tools"] == 25

        def call(name, arguments, *, fresh=True):
            return service.call(session, connector_name="iwencai", original_name=name, params=arguments,
                                workspace_id=workspace, turn_id=None, plan_id=planned, task_run_id=None,
                                agent="leader", fresh=fresh)

        with pytest.raises(DomainError) as denied:
            call("query_market_data", {"query": "贵州茅台2026年12月9日不复权收盘价", "limit": "1"})
        assert denied.value.code == "source_authorization_required"
        assert requested == []
        report["unauthorized_call_blocked_before_upstream"] = True

        examples = [
            ("query_market_data", {"query": "贵州茅台2026年12月9日不复权收盘价", "page": "1", "limit": "1"}),
            ("search_news", {"query": "贵州茅台", "size": "1"}),
        ]
        for name, _ in examples:
            policy = Policy(source="iwencai", tool=name, schema_hash=evidence.schema_hash(connector, name),
                            expected_version=0, basis="User-authorized isolated live acceptance",
                            valid_until=now() + timedelta(days=1), read=True,
                            retention="excerpt" if name.startswith("search_") else "response", retention_days=1, ttl_seconds=120)
            evidence.register(session, workspace, connector, name, policy)
        session.commit()
        for name, arguments in examples:
            result = call(name, arguments, fresh=name != "query_market_data")
            if name == "query_market_data":
                from finance_multiagent.application.delivery.results import service as delivery, quality
                cached = call(name, arguments, fresh=False)
                assert cached["cache_hit"] and cached["fetched_at"] == result["fetched_at"]
                assert cached["evidence_ids"] != result["evidence_ids"]
                for sample in (result, cached):
                    cell = next(c for c in sample["financial_facts"] if c["field_id"]=="close_raw_20261209")
                    ref = cell["evidence_ref"]
                    claim = quality.Claim(key="price",kind="fact",text=f"600519.SH 2026-12-09 不复权收盘价为{cell['value']}元",
                        subject="600519.SH",period="2026-12-09",unit="元",currency="CNY",
                        value=cell["value"],value_field=cell["field_id"],evidence=[ref])
                    source = delivery.read_evidence(session,session.get(Plan,planned),ref)
                    assert quality.check_claim(claim,{ref:source},{})["outcome"]=="passed"
                report["cached_price_verified"] = True
            assert result["status"] == "ok"
            assert result["evidence_ids"]
            for identity in result["evidence_ids"]:
                item = session.get(EvidenceItem, decode_id("ev", identity))
                detail = evidence.read_item(session, item)
                assert detail["locator"]["json_pointer"].startswith("/")
                assert detail["availability"] == "available"
                assert evidence.access_state(session, item.provenance_id, "export") == "restricted"
            report["calls"].append({"tool": name, "status": result["status"],
                                     "evidence_count": len(result["evidence_ids"]),
                                     "evidence_ids": result["evidence_ids"], "export": "restricted"})
        assert requested == [name for name, _ in examples]
        connector.enabled = False
        session.commit()
        with pytest.raises(DomainError):
            call(*examples[0])
        assert len(requested) == 2
        report["disabled_connector_blocked_before_upstream"] = True

    Path("/results/r6-iwencai-live-evidence.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
