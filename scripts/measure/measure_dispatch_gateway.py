"""Run inside the isolated worker. Dispatch samples use real SQL transactions rolled back before execution."""
from collections import Counter
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4
import json
import httpx
from langchain_core.messages import HumanMessage
from finance_multiagent.application.conversations.context import compact
from finance_multiagent.application.conversations.context import summarize
from finance_multiagent.application.sources.service import SourceService
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.application.research import plans
from finance_multiagent.application.research import task_worker as plan_executor


def measure(name, samples):
    assert samples, name
    print(json.dumps({"name":name,"n":len(samples),"p95_ms":round(sorted(samples)[ceil(.95*len(samples))-1],2)}),flush=True)


class TimedRegistry(SourceService):
    upstream_ms = 0
    def _upstream(self, *args):
        start = monotonic()
        try:
            return super()._upstream(*args)
        finally:
            self.upstream_ms = (monotonic()-start)*1000


def main():
    with httpx.Client(base_url="http://web/api/v1",timeout=20,trust_env=False) as client:
        response = client.post("/workspaces",json={"name":"调度验收 " + uuid4().hex[:8]})
        response.raise_for_status()
        workspace = response.json()["id"]
    dispatch = []
    for _ in range(10):
        with session_factory()() as db:
            plan = plans.create(db, {"workspace_id":workspace,"template":"report_comment","title":"开销测量",
                "source":"workflow","inputs":{"ticker":"600519.SH","as_of":"2026-11-27"},"mode_rationale":"派发测量"})
            db.flush()
            start = monotonic()
            ids = plan_executor.claim(db, plan, Counter())
            db.flush()
            assert ids
            dispatch.append((monotonic()-start)*1000)
            db.rollback()
    measure("dispatch_prepare_without_subgraph",dispatch)
    gateway = []
    reg = TimedRegistry()
    for ticker in ("600519.SH","000858.SZ","600036.SH","601318.SH","000001.SZ"):
        with session_factory()() as db:
            start=monotonic()
            result=reg.call(db, connector_name="fuyao",original_name="get_a_share_prices_snapshot",
                            params={"thscodes":ticker},workspace_id=decode_id("ws",workspace),turn_id=None,
                            plan_id=None,task_run_id=None,agent="data-research")
            assert not result["cache_hit"]
            gateway.append((monotonic()-start)*1000-reg.upstream_ms)
    measure("uncached_gateway_without_upstream",gateway)
    times=[]
    fallback=0
    with TemporaryDirectory() as folder:
        for i in range(5):
            start=monotonic()
            output=compact([HumanMessage("上次讨论的是复利与单利的区别。" * 600),HumanMessage("继续。")],
                           "qa:"+str(i),summarize,Path(folder),window=12000)
            assert output[0].type=="system"
            fallback+=int("context_truncated" in output[0].content)
            times.append((monotonic()-start)*1000)
    print(json.dumps({"fallback":fallback}),flush=True)
    measure("compaction_including_fallback",times)


if __name__=="__main__":
    main()
