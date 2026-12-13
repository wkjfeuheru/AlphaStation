"""Offline scripted providers, real service adapter and model-visible errors."""

import json
import os

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("FMA_BENCH_INTEGRATION") != "1", reason="dedicated benchmark stack"
)


@pytest.mark.parametrize("fault", ["J02", "J08"])
def test_model_can_observe_failure_and_recover_only_missing_data(
    factory, monkeypatch, fault
):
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
    task = next(t for t in cases() if t["id"] == fault)

    class Model:
        n = 0

        def request_size(self, request):
            return 1500

        async def complete(self, request, context):
            self.n += 1
            usage = {"input_tokens": 120, "output_tokens": 20}
            name = "query_finance_data"
            if self.n == 1:
                args = {"query": name}
                tool = "tool_search"
            elif self.n in (2, 3):
                tool = name
                symbols = task["symbols"]
                if self.n == 3:
                    message = json.dumps(request.messages[-1])
                    if fault == "J02":
                        assert "upstream_timeout" in message
                    else:
                        assert "600809" in message and "600519" not in message
                        symbols = ["600519", "000858"]
                args = {
                    "query": " ".join(symbols)
                    + (
                        " 2023年2024年2025年营业收入"
                        if fault == "J02"
                        else " 2025年归母净利润和经营现金流净额"
                    )
                }
            else:
                assert "600519" in json.dumps(request.messages[-1])
                return ModelResponse(content="fixture complete", usage=usage)
            return ModelResponse(
                tool_calls=[ToolCall(id=str(self.n), name=tool, arguments=args)],
                usage=usage,
            )

    result = run_isolated(factory, task, Model())
    assert result["faults"][0]["fault"] == fault
    assert len(result["business"]) == 2
    assert len(result["business"][1]["rows"]) == (3 if fault == "J02" else 2)
