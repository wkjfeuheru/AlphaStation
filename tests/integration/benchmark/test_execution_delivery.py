"""Scripted decisions with real engine, budget ledger, frozen replies and workspace."""

import json
import os

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("FMA_BENCH_INTEGRATION") != "1", reason="isolated benchmark stack"
)

QUERIES = {
    "A01": "贵州茅台 2025年 归母净利润",
    "C01": "泸州老窖 2023年 2024年 2025年 营业收入",
    "D01": "贵州茅台、五粮液 2025年 营业收入 归母净利润",
    "D02": "五粮液、泸州老窖、山西汾酒 2025年 总资产 总负债",
    "E01": "贵州茅台、五粮液、泸州老窖、山西汾酒、洋河股份 2024年 2025年 营业收入",
    "J01": "贵州茅台 2025年 归母净利润",
}


@pytest.mark.parametrize("key", QUERIES)
def test_delivery_from_receipts(factory, tmp_path, monkeypatch, key):
    from benchmarks.execution.pilot import schedule, adjudicate_case, Files
    from benchmarks.execution.runner import run_isolated
    from finance_multiagent.harness.core.contracts import ModelResponse, ToolCall

    task = next(t for t in schedule() if t["id"] == key)
    _, calls, tokens, seconds = task["limits"]
    monkeypatch.setenv(
        "FMA_RESEARCH_BUDGET_CONFIG",
        json.dumps(
            dict(
                tokens=dict(limit=tokens),
                tool_calls=dict(limit=calls),
                execution_ms=dict(limit=seconds * 1000),
                recoveries=dict(limit=3),
                cost_cny=dict(limit=0),
            )
        ),
    )
    name = "query_finance_data"

    class Offline:
        turn = 0
        rows = None

        def request_size(self, request):
            return 1100

        async def complete(self, request, context):
            self.turn += 1
            usage = dict(input_tokens=100, output_tokens=20)
            assert request.response_schema and "scale=1" in request.system_prompt
            assert "只查询" in request.system_prompt
            assert "不要在 JS 中再次取数" in request.system_prompt

            def call(tool, args):
                return ModelResponse(
                    tool_calls=[ToolCall(id=str(self.turn), name=tool, arguments=args)],
                    usage=usage,
                )

            if self.turn == 1:
                assert name in {t["name"] for t in request.tools}
                assert "tool_load" not in {t["name"] for t in request.tools}
                assert "纯概念" in request.system_prompt
                assert "单期单指标原值只查这一项" in request.system_prompt
                assert "计算、筛选或明确要求核验" in request.system_prompt
            if self.turn == 1 or (key == "J01" and self.turn == 2):
                if self.turn == 2:
                    assert "upstream_timeout" in str(request.messages[-1])
                    assert "部分成功只补缺项" in request.system_prompt
                return call(name, {"query": QUERIES[key]})
            if self.rows is None:
                assert "齐全且无冲突就停止取数" in request.system_prompt
                data = json.loads(request.messages[-1]["content"])
                assert data["synthetic"] and all(
                    v == dict(unit="元", currency="CNY", scale=1)
                    for v in data["units"].values()
                )
                self.rows = data["datas"]
                if key == "D01":
                    self.rows = sorted(
                        [
                            dict(
                                symbol=r["symbol"],
                                year=r["year"],
                                value=round(r["profit"] / r["revenue"], 4),
                            )
                            for r in self.rows
                        ],
                        key=lambda r: -r["value"],
                    )
                if key == "E01":
                    prev = {
                        r["symbol"]: r["revenue"]
                        for r in self.rows
                        if r["year"] == 2024
                    }
                    self.rows = [
                        dict(
                            symbol=r["symbol"],
                            year=2025,
                            value=round(r["revenue"] / prev[r["symbol"]] - 1, 4),
                        )
                        for r in self.rows
                        if r["year"] == 2025
                        and r["revenue"] * 10 > 11 * prev[r["symbol"]]
                    ]
                if key == "D02":
                    content = "symbol,year,assets,debt\n" + "".join(
                        "{symbol},{year},{assets},{debt}\n".format(**r)
                        for r in self.rows
                    )
                    return call("write", dict(path="report.csv", content=content))
            packet = dict(rows=self.rows, notes="合成快照，原值为元")
            return ModelResponse(
                content=json.dumps(packet), structured=packet, usage=usage
            )

    result = run_isolated(factory, task, Offline(), files=Files(tmp_path))
    timing = result["timing"]
    assert timing["runner_ms"] >= timing["initialization_ms"] > 0
    assert timing["totals_ms"]["checkpoint_commit"] > 0
    assert timing["totals_ms"]["budget_reserve"] > 0
    for stage in ("model", "budget_reserve", "budget_settle"):
        assert sum(e["stage"] == stage for e in timing["spans"]) == result["requests"]
    assert all(d["name"] != "tool_search" for d in result["decisions"])
    assert result["delivery_notes"] == "合成快照，原值为元"
    assert set(json.loads(result["answer"])) == {"rows"}
    assert "notes" not in result["files"].get("report.csv", "")
    assessment = adjudicate_case(task, result)
    assert assessment["verdict"] == "pass"
    expected = 2 if key == "J01" else 1
    assert assessment["metrics"]["AA"] == [expected, expected]
    assert assessment["metrics"]["DCR"] == [0, expected]
    assert (
        assessment["metrics"]["fact_recall"][0]
        == assessment["metrics"]["fact_recall"][1]
    )
    if key == "J01":
        assert result["observed_fault"]
