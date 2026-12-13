"""Opt-in genuine model + Iwencai + JS sandbox. One paid data request for two calls."""
import os
from datetime import timedelta
from threading import Event, Thread
from uuid import uuid4

import pytest
from sqlalchemy import select

pytestmark = pytest.mark.skipif(os.getenv("FMA_FINANCIAL_REVIEW_LIVE") != "1", reason="live integration only")


def test_direct_and_program_share_query_and_submit_reviewable_claims(factory, planned, monkeypatch):
    from finance_multiagent.application.delivery.results import quality, review, service
    from finance_multiagent.application.operations.model_budget import ModelBudget
    from finance_multiagent.application.provenance import evidence
    from finance_multiagent.application.research.agent_tools import planner_tools
    from finance_multiagent.application.research.execution import REGISTRY
    from finance_multiagent.application.research.root_worker import _heartbeat
    from finance_multiagent.application.runtime import run_agent
    from finance_multiagent.application.workspaces.knowledge_requests import Policy
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.infrastructure.models.client import NativeChatModel
    from finance_multiagent.infrastructure.persistence.checkpoints import SqlCheckpointStore
    from finance_multiagent.infrastructure.persistence.models.models import Connector, Plan, ProvenanceRecord
    from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
    from finance_multiagent.shared.clock import now
    from support.profit_chain import claim

    tool = "query_market_data"
    qualified = "iwencai::" + tool
    query = "600519.SH 贵州茅台 2025年12月31日 不复权收盘价"
    with factory() as session:
        plan = session.get(Plan, planned)
        connector = Connector(id=uuid4(), name="iwencai", display_name="Live cache review", kind="mcp",
            transport="streamable_http", endpoint=os.environ["FMA_IWENCAI_MCP_URL"],
            auth_ref="env:FMA_IWENCAI_MCP_TOKEN", headers_json={"auth_type":"bearer"}, is_builtin=True,
            enabled=True, created_by="test", created_at=now(), updated_at=now(), discovered_tools=[], enabled_tools=[])
        session.add(connector)
        session.flush()
        assert REGISTRY.handshake(session,connector)["tools_discovered"] == 25
        evidence.register(session,plan.workspace_id,connector,tool,Policy(source="iwencai",tool=tool,
            schema_hash=evidence.schema_hash(connector,tool),valid_until=now()+timedelta(hours=1),
            expected_version=0, basis="Explicit isolated acceptance",read=True,retention="response",
            retention_days=1,ttl_seconds=600))
        session.commit()

    owner,profile,workspace = claim(factory,planned)
    # This test invokes the loop directly. Freeze the granted surface as root_worker.dispatch does.
    from finance_multiagent.application.research import root_state
    from finance_multiagent.application.research.root_worker import spec
    from finance_multiagent.application.research.execution import surface, tool_hash
    with factory() as session:
        plan, run = root_state.guard(session, owner)
        agent = spec(plan)
        run.tool_surface_hash = tool_hash(agent, surface(session,agent), plan.source)
        session.commit()
    native = NativeChatModel(model=os.environ["MODEL_STANDARD"], api_key=os.environ["MODEL_KEY"],
                             base_url=os.environ["MODEL_URL"],timeout=35)
    class Bounded:
        calls = 0
        def request_size(self,request):
            return native.request_size(request)
        async def complete(self,request,context):
            self.calls += 1
            assert self.calls <= 4, "live model request cap exceeded"
            return await native.complete(request.override(max_output_tokens=1800),context)
    calls = []
    original = REGISTRY._upstream
    def counted(connector,name,arguments):
        assert not calls and arguments.get("query") == query, "live data request cap or scope exceeded"
        calls.append(name)
        return original(connector,name,arguments)
    monkeypatch.setattr(REGISTRY,"_upstream",counted)
    done, stopped = Event(), Event()
    heartbeat = Thread(target=_heartbeat,args=(owner,done,stopped),daemon=True)
    marker = ROOT_OWNER.set(owner)
    heartbeat.start()
    try:
        for mode in ["direct","ptc"]:
            instruction = ('直接调用 iwencai__query_market_data，参数仅含 query、limit="1"、page="1"，禁止使用 execute_code。'
                if mode=="direct" else
                '仅调用 execute_code，tools=["iwencai::query_market_data"]，JS代码用 '
                'const r=await tools.call("iwencai::query_market_data",{query:input.query,limit:"1",page:"1"},"price"); '
                'return {summary:JSON.stringify(r.financial_facts)}; 并在 parameters.query 填入指定的查询原文。')
            output,_,_ = run_agent(mode="task",tools=planner_tools(owner,"cache-live"),preload_tools=[qualified],
                checkpoint_thread=f"live-cache:{planned}:{mode}",on_token=lambda *_:None,should_stop=stopped.is_set,
                model=Bounded(),saver=SqlCheckpointStore(factory.kw["bind"]),budget=ModelBudget(workspace,"leader",plan_id=planned),
                profile=profile.model_copy(update={"ptc": mode=="ptc"}),output_schema=quality.ResultBody,
                user_text=instruction+"查询原文严格为「"+query+"」。只查询一次，然后提交 kind=answer，包含一条不复权收盘价 fact。",
                prompt=review.RESULT_INSTRUCTIONS)
            body = quality.ResultBody.model_validate_json(output)
            assert len(body.claims)==1 and body.claims[0].value_field=="close_raw_20251231"
            with factory() as session:
                plan = session.get(Plan,planned)
                sources = {ref:service.read_evidence(session,plan,ref) for ref in body.refs}
                checks = quality.checks(body,sources,{},require_fact=True)
                assert all(c["outcome"]=="passed" for c in checks), [c["rule"] for c in checks]
                row = session.scalar(select(ProvenanceRecord).where(ProvenanceRecord.plan_id==planned)
                                     .order_by(ProvenanceRecord.created_at.desc()).limit(1))
                assert row.cache_hit == (mode=="ptc")
                assert set(body.refs) <= set(evidence.refs_for(session,row.id))
                if mode=="ptc":
                    assert session.scalar(select(ToolInvocation.id).where(ToolInvocation.plan_id==planned,
                        ToolInvocation.tool=="execute_code",ToolInvocation.status=="succeeded"))
        assert calls==[tool]
    finally:
        done.set()
        heartbeat.join()
        ROOT_OWNER.reset(marker)
