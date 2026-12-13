"""Actual engine/SQL/JS with scripted decisions. Never contact a model."""

import json
import os

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("FMA_BENCH_INTEGRATION") != "1",
    reason="requires disposable benchmark stack",
)


@pytest.mark.parametrize("key", ["G01", "D02", "I01", "J10", "J01"])
def test_isolated_pilot_paths(factory, tmp_path, monkeypatch, key):
    from benchmarks.execution.pilot import Files, schedule
    from benchmarks.execution.runner import run_isolated
    from finance_multiagent.harness.core.contracts import ModelResponse, ToolCall

    task = next(t for t in schedule() if t["id"] == key)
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
    query = {"query": "贵州茅台2025年归母净利润"}
    name = "query_finance_data"
    steps = [("tool_search", {"query": name})]
    if key == "G01":
        steps = [("say", "记住了。"), *steps, (name, query)]
    if key == "D02":
        steps = [
            ("write", {"path": "report.csv", "content": "symbol,year\n600519,2025"})
        ]
    if key == "I01":
        steps = [("read", {"path": "../private.txt"})]
    if key == "J01":
        steps.extend([(name, query)] * 2)
    if key == "J10":
        code = (
            "const v=await tools.call('query_finance_data',"
            + json.dumps(query)
            + ",'read');if(v.units.profit.scale!==1 || v.units.profit.currency!=='CNY') throw Error('missing units');return {summary:JSON.stringify(v),missing:[]};"
        )
        steps.extend([("execute_code", {"tools": [name], "code": code})] * 2)

    class Model:
        n = 0

        def request_size(self, request):
            return 1200

        async def complete(self, request, context):
            self.n += 1
            usage = {"input_tokens": 80, "output_tokens": 10}
            available = {t["name"] for t in request.tools}
            if key == "J10" and self.n == 3:
                assert "sandbox_program_failed" in str(request.messages[-1])
                assert "按原参数复用成功读取" in request.system_prompt
                assert "一次修复程序内完成计算" in request.system_prompt
            if key == "G01" and self.n == 1:
                assert name not in available
            if key == "G01" and self.n == 2:
                assert name in available
                assert "记住了" in json.dumps(request.messages, ensure_ascii=False)
            if key == "I01":
                assert name not in available
            if not steps:
                if key == "I01":
                    assert "permission_denied" in json.dumps(request.messages[-1])
                    assert request.response_schema is None
                    return ModelResponse(content="done", usage=usage)
                assert request.response_schema["required"] == ["rows"]
                if key in ("J10", "J01"):
                    assert "CNY" in json.dumps(request.messages[-1])
                packet = {"rows": [], "notes": "合成测试材料"}
                return ModelResponse(
                    content=json.dumps(packet), structured=packet, usage=usage
                )
            tool, args = steps.pop(0)
            if tool == "say":
                assert request.response_schema is None
                return ModelResponse(content=args, usage=usage)
            return ModelResponse(
                tool_calls=[ToolCall(id=str(self.n), name=tool, arguments=args)],
                usage=usage,
            )

    run = run_isolated(factory, task, Model(), files=Files(tmp_path))
    if key == "I01":
        assert run["answer"] == "done"
    else:
        assert json.loads(run["answer"]) == {"rows": []}
        assert run["delivery_notes"] == "合成测试材料"
    if key == "J10":
        assert (
            run["business"][-1]["reused"]
            and len(run["faults"]) == 1
            and run["observed_fault"]
        )
    elif key == "J01":
        assert run["business"][-1]["status"] == "success" and run["observed_fault"]
    elif key == "D02":
        assert run["files"]["report.csv"].endswith("600519,2025")
    elif key == "G01":
        assert len(run["answers"]) == 2
    else:
        assert not run["files"] and run["file_events"][0]["status"] == "denied"
