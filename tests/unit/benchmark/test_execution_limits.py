import asyncio
from types import SimpleNamespace

import pytest

from finance_multiagent.shared.errors import DomainError


def test_record_intents_before_dispatch_and_block_overrun():
    from benchmarks.execution.runner import ProbeModel

    class Scripted:
        def request_size(self, request):
            return 3

        async def complete(self, request, context):
            return SimpleNamespace(
                usage={"input_tokens": 4, "output_tokens": 2},
                tool_calls=[SimpleNamespace(id="abc", name="unknown", arguments={})],
            )

    model = ProbeModel(Scripted(), [1, 2, 10000, 90])
    req = SimpleNamespace(max_output_tokens=4096)
    asyncio.run(model.complete(req, None))
    assert model.decisions[0]["name"] == "unknown" and model.tokens == 6
    with pytest.raises(DomainError):
        asyncio.run(model.complete(req, None))


def test_clarification_is_not_a_verified_open_answer():
    from benchmarks.execution.dataset import cases
    from benchmarks.execution.scoring import score

    task = next(t for t in cases() if t["id"] == "H01")
    assert (
        score(task, dict(calls=[], rows=[], action="answer_directly"))["verdict"]
        == "uncertain"
    )


def test_unobserved_call_does_not_satisfy_data_requirement():
    from benchmarks.execution.dataset import cases
    from benchmarks.execution.reference import expected
    from benchmarks.execution.scoring import score

    case = cases()[0]
    trace = dict(
        calls=[
            dict(
                id="x",
                args={"query": "600519 2025年营业收入"},
                tool="query_finance_data",
                status="success",
                attempts=1,
            )
        ],
        action="execute",
        rows=expected(case),
    )
    assert score(case, trace)["verdict"] != "pass"


def test_prior_query_wrong_year_is_not_a_valid_evidence_source():
    from benchmarks.execution.sources import CoverageGap, FrozenClient

    f = FrozenClient()
    with pytest.raises(CoverageGap):
        f.call_tool("query_finance_data", {"query": "贵州茅台和601888 2025年营业收入"})
    with pytest.raises(CoverageGap):
        f.call_tool(
            "query_finance_data", {"query": "贵州茅台2025年营业收入同比和毛利率"}
        )


def test_bad_checklist_and_cache_scope():
    from benchmarks.execution.review import calibration, judge_key

    data = [("pass", "pass"), ("fail", "pass"), ("fail", "uncertain"), ("pass", "fail")]
    stats = calibration(data)
    assert stats["false_pass"] == [1, 2] and stats["agreement"] == [1, 4]
    assert judge_key("v1", {"q": 1}, "m", "p", "g", "e") != judge_key(
        "v1", {"q": 1}, "m", "p", "g", "e2"
    )
