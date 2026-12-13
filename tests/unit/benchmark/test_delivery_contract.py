"""Regression checks for units, strict delivery and isolated historical scoring."""

import json

import pytest
from jsonschema import Draft202012Validator

from benchmarks.execution.dataset import cases
from benchmarks.execution.pilot import schedule
from benchmarks.execution.sources import (
    FIN,
    MARKET,
    SEARCH,
    SELECT,
    CoverageGap,
    FrozenClient,
)


def test_receipts_have_unscaled_cny_and_only_relevant_fields():
    client = FrozenClient()
    for tool, query, fields in [
        (FIN, "贵州茅台 2025年 归母净利润", {"profit": "元"}),
        (FIN, "泸州老窖 2023年 2024年 2025年 营业收入", {"revenue": "元"}),
        (FIN, "000858 2025年 总资产 总负债", {"assets": "元", "debt": "元"}),
        (SELECT, "贵州茅台 2025年 营业收入同比增长率超过10%", {"revenue": "元"}),
        (MARKET, "600519 2025年 收盘价", {"close": "元/股"}),
    ]:
        result = client.call_tool(tool, {"query": query})
        assert result["synthetic"] is True
        assert result["units"] == {
            k: dict(currency="CNY", unit=v, scale=1) for k, v in fields.items()
        }
        info = next(d for d in client.list_tools() if d["name"] == tool)
        assert "合成" in info["description"] and "元" in info["description"]
    text = client.call_tool(SEARCH[1], {"query": "贵州茅台 2025年 公告"})
    assert "units" not in text
    with pytest.raises(CoverageGap):
        client.call_tool(FIN, {"query": "贵州茅台 2025年 归母净利润 亿元"})


def test_expected_columns_follow_task_not_gold():
    from benchmarks.execution.delivery import schema_for
    from benchmarks.execution.reference import expected

    for task in cases() + schedule():
        schema = schema_for(task)
        if task["action"] != "execute":
            assert schema is None
            continue
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate({"rows": expected(task)})
        assert all(symbol not in json.dumps(schema) for symbol in task["symbols"])
    g = next(t for t in schedule() if t["id"] == "G01")
    assert schema_for(g, 1) is None and schema_for(g, 2)


def test_notes_separate_and_values_are_never_repaired():
    from benchmarks.execution.delivery import schema_for, unpack

    schema = schema_for(schedule()[0])
    rows = [dict(symbol="600519", year=2025, profit=8400000000)]
    body, notes = unpack(json.dumps(dict(rows=rows, notes="explain")), schema)
    assert json.loads(body) == dict(rows=rows) and notes == "explain"


@pytest.mark.parametrize(
    "bad",
    [
        {"rows": [], "growth_rates": []},
        {"rows": [dict(symbol="000858", year=2025, value="0.3")]},
        {"rows": [dict(symbol="000858", year=2025, value=0.3, profit=2)]},
        {"rows": [dict(symbol="858", year=2025, value=0.3)]},
        {"rows": [dict(symbol="000858", year="2025", value=0.3)]},
        {"rows": [dict(symbol="000858", year=2025)]},
        {"rows": [dict(symbol="000858", year=2025, value=float("nan"))]},
        {"notes": "no submission"},
    ],
)
def test_no_silent_shape_repair(bad):
    from benchmarks.execution.delivery import schema_for, unpack

    t = next(t for t in schedule() if t["id"] == "E01")
    schema = schema_for(t)
    for text in [
        json.dumps(bad),
        '{"rows":[],"rows":[]}',
        '说明 {"rows":[]}',
        '{"rows":[]} 说明',
    ]:
        with pytest.raises(ValueError):
            unpack(text, schema)


def test_snapshot_contract_detects_rehashed_unit_tampering(tmp_path):
    from benchmarks.execution.dataset import build, hashes, load, write

    build(tmp_path)
    p = tmp_path / "snapshots/units.json"
    data = json.loads(p.read_text("utf8"))
    data["profit"]["scale"] = 100000000
    write(p, data)
    manifest = tmp_path / "manifest.json"
    write(
        manifest, dict(json.loads(manifest.read_text("utf8")), files=hashes(tmp_path))
    )
    with pytest.raises(ValueError):
        load(tmp_path)


def test_scoring_stays_strict_on_rows_notes_and_percentages():
    from benchmarks.execution.delivery import VERSION, schema_for, unpack
    from benchmarks.execution.pilot import adjudicate_case
    from benchmarks.execution.scenarios import exercise

    task = next(t for t in schedule() if t["id"] == "E01")
    tape = exercise(task)
    calls = [dict(c, origin="direct") for c in tape["calls"]]
    rows = tape["rows"]
    packet = dict(rows=rows, notes="private explanation")
    answer, _ = unpack(json.dumps(packet), schema_for(task))
    run = dict(business=calls, decisions=[], answer=answer, delivery_version=VERSION)
    assert adjudicate_case(task, run)["verdict"] == "pass"
    for invalid in (
        json.dumps(packet),
        json.dumps(dict(rows=rows, growth_rates=rows)),
        json.dumps(dict(rows=[dict(r, value=r["value"] * 100) for r in rows])),
    ):
        assert adjudicate_case(task, dict(run, answer=invalid))["verdict"] == "fail"


def test_provider_payload_exposes_final_contract_without_business_facts():
    from benchmarks.execution.delivery import schema_for
    from finance_multiagent.harness.core.contracts import ModelRequest
    from finance_multiagent.infrastructure.models.openai import RESULT_TOOL, payload

    task = schedule()[0]
    request = ModelRequest([], [], response_schema=schema_for(task))
    wire = payload(request, "test")
    result = wire["tools"][-1]["function"]
    assert result["name"] == RESULT_TOOL
    assert set(result["parameters"]["properties"]["rows"]["items"]["required"]) == {
        "symbol",
        "year",
        "profit",
    }
    assert "600519" not in json.dumps(result)
