"""Real DB, Redis and JS sandbox. Only the data provider is a deterministic fixture."""
import os
from threading import Event, Thread
from uuid import UUID

import pytest

from support.profit_chain import finance_source, claim, TOOL
from support.profit_data import material

pytestmark = pytest.mark.skipif(os.getenv("FMA_S4_TEST") != "1", reason="isolated Docker required")


def test_direct_to_ptc_same_row_growth_and_frozen_review(factory, planned, finance_source, monkeypatch):
    from finance_multiagent.application.research import root_state
    from finance_multiagent.application.research.execution import REGISTRY
    from finance_multiagent.application.research.root_worker import _heartbeat
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.application.workspaces import knowledge_requests as settings
    from finance_multiagent.application.delivery.results import quality, service, review
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.harness.runtime.invocations import tool_call_id
    from finance_multiagent.harness.core.contracts import RuntimeContext, RunContext
    from finance_multiagent.harness.capabilities.ptc.middleware import PTCMiddleware
    from finance_multiagent.composition.agents import program_runtime
    from finance_multiagent.infrastructure.persistence.models.models import Plan, ProvenanceRecord
    from finance_multiagent.infrastructure.persistence.models.knowledge import ProvenanceAccess
    from finance_multiagent.harness.tools.registry import model_name
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.shared.ids import encode_id, decode_id
    calls = []
    def fetch(connector, tool, arguments):
        calls.append(arguments)
        return material()
    monkeypatch.setattr(REGISTRY, "_upstream", fetch)
    owner, profile, workspace = claim(factory, planned)
    public = encode_id("ws", workspace)
    context = RuntimeContext(RunContext(str(workspace), "test", str(owner["run_id"]), "profit", "main",
                             allowed_tools=frozenset([model_name(TOOL)])))
    done, stopped = Event(), Event()
    heartbeat = Thread(target=_heartbeat, args=(owner, done, stopped), daemon=True)
    root_token = ROOT_OWNER.set(owner)
    call_token = tool_call_id.set("growth")
    heartbeat.start()
    try:
        with factory() as session:
            plan = session.get(Plan, planned)
            marker = actor_id.set(UUID(plan.root_spec["initiator_id"]))
            try:
                with pytest.raises(DomainError, match="管理员"):
                    settings.cache_settings(public, session)
                monkeypatch.setattr(settings, "network_admin", lambda actor: True)
                rule, = settings.cache_settings(public,session)["items"]
                assert not rule["ttl_seconds"]
                update = settings.CacheUpdate(source="iwencai", tool=rule["tool"], expected_version=rule["version"],
                                              ttl_seconds=120)
                settings.update_cache(public,update,session)
                with pytest.raises(DomainError,match="版本"):
                    settings.update_cache(public,update,session)
                session.rollback()
            finally:
                actor_id.reset(marker)
            args = dict(connector_name="iwencai", original_name="query_finance_data",
                        workspace_id=workspace, plan_id=planned, task_run_id=None, turn_id=None, agent="leader",
                        params={"query":"600519.SH 2025年和2024年归母净利润"})
            direct = REGISTRY.call(session, **args)
            assert not direct["cache_hit"] and len(direct["financial_facts"])==2
        result = PTCMiddleware(program_runtime(owner)).execute({
            "tools":[TOOL], "required_outputs":["calculation.json"], "code":"""
const response = await tools.call("iwencai::query_finance_data",{query:"600519.SH 2025年和2024年归母净利润"},"query");
const cells = Object.fromEntries(response.financial_facts.map(x=>[x.period,Number(x.value)]));
const value = (cells['2025-12-31']-cells['2024-12-31'])*100/cells['2024-12-31'];
await (await import("node:fs/promises")).writeFile(output+"/calculation.json", JSON.stringify({value}));
return {summary:JSON.stringify({status:"ok",result:value})};
"""},context)
        assert len(calls)==1
        ref, = result["evidence_ids"]
        assert ref != direct["evidence_ids"][0]
        assert len(result["financial_facts"])==2
        with factory() as session:
            plan, run = root_state.guard(session,owner)
            cached = session.get(ProvenanceRecord, decode_id("prv",result["provenance_ids"][0]))
            assert cached.cache_hit
            assert session.get(ProvenanceAccess,cached.id).expires_at <= session.get(
                ProvenanceAccess, decode_id("prv", direct["provenance_id"])).expires_at
            growth = quality.Claim(key="growth", kind="calculation",subject="600519.SH", period="2025-12-31",
                unit="%", value="20", text="600519.SH 2025-12-31 归母净利润增长率为20%", evidence=[ref],
                calculation="calc_"+result["execution_id"], calculation_rule="decimal-percent_change.v1",
                calculation_output=result["artifact_refs"][0]["artifact_id"],
                calculation_input_bindings=[{"evidence_ref":ref,"field_id":"parent_net_profit_"+year+"1231"}
                                            for year in ("2024","2025")])
            review.start_review(session,owner,plan,run,quality.ResultBody(summary=growth.text,claims=[growth]))
            session.commit()
            version, _, _ = review.current(session,plan)
            assert service.review_state(session,version.id)=="passed", review.proposal_feedback(session,plan)
            from finance_multiagent.application.automations.verification import verified_financial_outputs
            from finance_multiagent.application.research.result_context import root_financial_facts
            assert verified_financial_outputs(session,plan,run.output_ports) == {
                result["execution_id"]: set(result["provenance_ids"])}
            assert len(root_financial_facts(session,plan,result["provenance_ids"]))==2
            from finance_multiagent.application.provenance import evidence
            from finance_multiagent.infrastructure.persistence.models.models import Connector
            from sqlalchemy import select
            connector = session.scalar(select(Connector).where(Connector.name=="iwencai"))
            policy = evidence.latest(session,workspace,"iwencai","query_finance_data")
            evidence.register(session, workspace, connector, policy.tool, settings.Policy.model_validate({
                **policy.use, "source":policy.source,"tool":policy.tool,"expected_version":policy.version,
                "basis":policy.basis,"valid_until":policy.valid_until,"read":False}))
            session.commit()
            assert not root_financial_facts(session,plan,result["provenance_ids"])
            with pytest.raises(DomainError,match="授权"):
                REGISTRY.call(session,**args)
            assert len(calls)==1
    finally:
        done.set()
        heartbeat.join()
        tool_call_id.reset(call_token)
        ROOT_OWNER.reset(root_token)
