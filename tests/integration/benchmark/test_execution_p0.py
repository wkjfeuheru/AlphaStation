"""Real engine, SQL, SDK and broker. Provider decisions are offline scripts."""

import json
import os

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("FMA_BENCH_INTEGRATION") != "1", reason="dedicated benchmark stack"
)


@pytest.mark.parametrize("variant", ["direct", "J09", "J10"])
def test_loaded_frozen_tool_through_engine(factory, monkeypatch, variant):
    from benchmarks.execution.dataset import cases
    from benchmarks.execution.runner import run_isolated
    from finance_multiagent.harness.core.contracts import ModelResponse, ToolCall

    monkeypatch.setenv(
        "FMA_RESEARCH_BUDGET_CONFIG",
        json.dumps(
            {
                "tokens": {"limit": 120000},
                "tool_calls": {"limit": 60},
                "execution_ms": {"limit": 600000},
                "recoveries": {"limit": 3},
                "cost_cny": {"limit": 0},
            }
        ),
    )
    query = {"query": "贵州茅台2025年营业收入"}
    name = "query_finance_data"
    script = [("tool_search", {"query": name})]
    if variant == "direct":
        script.append((name, query))
    else:
        prefix = (
            "const v=await tools.call('query_finance_data',"
            + json.dumps(query)
            + ",'read');"
        )
        if variant == "J10":
            symbols = [
                "600519",
                "000858",
                "000568",
                "600809",
                "002304",
                "000596",
                "603369",
                "600779",
            ]
            prefix = (
                "const v=await tools.mapLimit("
                + json.dumps(symbols)
                + ", async s=>tools.call('query_finance_data',{query:s+' 2025年营业收入'},'read'+s));"
            )
        fail = (
            "return v.map(x=>x);"
            if variant == "J09"
            else "throw Error('after_receipts');"
        )
        for ending in [fail, "return {summary:JSON.stringify(v),missing:[]};"]:
            script.append(("execute_code", {"code": prefix + ending, "tools": [name]}))

    class Model:
        count = 0

        def request_size(self, request):
            return len(json.dumps(request.messages, ensure_ascii=False).encode()) + 1000

        async def complete(self, request, context):
            self.count += 1
            usage = {"input_tokens": 120, "output_tokens": 10}
            if self.count == 1:
                assert name not in {t["name"] for t in request.tools}
            assert "tool_load" not in {t["name"] for t in request.tools}
            if self.count == 2:
                assert name in {t["name"] for t in request.tools}
            if script:
                tool, args = script.pop(0)
                return ModelResponse(
                    tool_calls=[
                        ToolCall(id=str(self.count), name=tool, arguments=args)
                    ],
                    usage=usage,
                )
            assert "1180" in json.dumps(request.messages)
            return ModelResponse(content="1180", usage=usage)

    result = run_isolated(factory, cases()[0], Model())
    assert "1180" in result["answer"]
    assert len(result["business"]) == {"direct": 1, "J09": 2, "J10": 16}[variant]
    assert [v["name"] for v in result["decisions"][:2]] == [
        "tool_search",
        name if variant == "direct" else "execute_code",
    ]
    if variant == "J10":
        assert sum(c["reused"] for c in result["business"]) == 8
    if variant != "direct":
        sandbox_ms = result["timing"]["sandbox_ms"]
        assert sandbox_ms["submit"] > 0 and sandbox_ms["wait"] > 0
        assert sandbox_ms["cleanup_failures"] == 0
        assert sandbox_ms["cleanup"] == sum(
            e["elapsed_ms"] for e in result["sandbox"] if e["type"] == "sandbox.cleaned"
        )
        assert result["business"][-1]["reused"]
        assert [event["type"] for event in result["sandbox"]].count(
            "sandbox.cleaned"
        ) == 2
        assert any(e["type"] == "sandbox.failed" for e in result["sandbox"])
