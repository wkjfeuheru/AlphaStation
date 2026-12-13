"""Business precision applies at delivery, never to input facts or ranking."""

import pytest

from benchmarks.execution.dataset import cases
from benchmarks.execution.pilot import schedule
from benchmarks.execution.scenarios import exercise
from benchmarks.execution.scoring import compare, score


def test_precision_instructions_follow_deliverable():
    prompts = {t["id"]: t["turns"][-1] for t in cases()}
    pilot = {t["id"]: t["turns"][-1] for t in schedule()}
    for sheet in (prompts, pilot):
        assert all("六位小数" not in text for text in sheet.values())
        assert "原始精度" in sheet["A01"] and "原始精度" in sheet["D02"]
        assert "小数" not in sheet["B01"]
        for key in ("D01", "E01", "F01", "J10"):
            assert "百分比" in sheet[key] and "两位小数" in sheet[key]
    assert "两位小数" in prompts["A04"]
    assert "倍数" in prompts["D04"] and "倍数" in prompts["E02"]
    assert "百分比" in prompts["F02"]
    assert "0.1234" in pilot["F01"]


@pytest.mark.parametrize(
    "key,places",
    [("D01", 4), ("F02", 4), ("E01", 4), ("D04", 2), ("E02", 2), ("F03", 2)],
)
def test_rounded_delivery_accepted_but_wrong_unit_or_last_digit_fails(key, places):
    task = next(t for t in cases() if t["id"] == key)
    trace = exercise(task)
    for row in trace["rows"]:
        row["value"] = round(row["value"], places)
    assert score(task, trace)["verdict"] == "pass"
    row = trace["rows"][0]
    original = row["value"]
    for wrong in (
        original * 100,
        original + 10**-places,
        str(original),
        True,
        float("inf"),
    ):
        row["value"] = wrong
        assert "E11-03" in score(task, trace)["failures"]


@pytest.mark.parametrize(
    "key,expected,actual",
    [
        ("close", 12.345, 12.35),
        ("pe", -10.125, -10.13),
        ("pb", 0.556, 0.56),
        ("revenue", 1234567890.12, 1234567890.12),
    ],
)
def test_field_rounding_and_exact_source_amounts(key, expected, actual):
    row = dict(symbol="600519", year=2025)
    gold = [dict(row, **{key: expected})]
    assert not compare(gold, [dict(row, **{key: actual})], False)
    assert compare(gold, [dict(row, **{key: actual + 0.01})], False) == ["E11-03"]


def test_rounding_cannot_mask_rank_error():
    gold = [
        dict(symbol=s, year=2025, value=v) for s, v in [("A", 0.07122), ("B", 0.07118)]
    ]
    rounded = [dict(row, value=0.0712) for row in gold]
    assert compare(gold, rounded, True) == []
    assert compare(gold, rounded[::-1], True) == ["E11-02"]


def test_csv_exact_amount_with_insignificant_zeroes():
    task = next(t for t in cases() if t["id"] == "D02")
    trace = exercise(task)
    first = str(trace["rows"][0]["assets"])
    content = trace["files"]["report.csv"]
    trace["files"]["report.csv"] = content.replace(
        "," + first + ",", "," + first + ".00,", 1
    )
    assert score(task, trace)["verdict"] == "pass"
    trace["files"]["report.csv"] = content.replace(
        "," + first + ",", "," + first + ".01,", 1
    )
    assert "E11-04" in score(task, trace)["failures"]
