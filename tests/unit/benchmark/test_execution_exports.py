import pytest


def test_export_ledger_preserves_order_and_detects_drift():
    from scripts.measure.execution_exports import link_budget

    tasks = [dict(id="A01", limits=[8, 10, 30000, 90])]
    runs = [dict(id="A01", usage=[dict(input_tokens=32, output_tokens=7)])]
    sql = [dict(tokens=39, cap=30000, requests=[dict(settled=39, status="settled")])]
    assert link_budget(tasks, runs, sql)[0]["case_id"] == "A01"
    with pytest.raises(ValueError):
        link_budget(tasks, runs, sql * 2)
    sql[0]["requests"][0]["settled"] = 40
    with pytest.raises(ValueError):
        link_budget(tasks, runs, sql)


def test_no_review_is_implied_by_an_empty_file(tmp_path):
    from scripts.measure.execution_exports import write_lines, fraction

    write_lines(tmp_path / "human.jsonl", [])
    assert not (tmp_path / "human.jsonl").read_bytes()
    assert fraction({}, "AA") == "N/A"
    assert fraction({"AA": {"numerator": 2, "denominator": 4}}, "AA") == "2/4 (50.0%)"
