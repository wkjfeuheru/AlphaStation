import json

import pytest


def test_rehashed_bad_gold_cannot_pass(tmp_path):
    from benchmarks.execution.dataset import build, hashes, load

    build(tmp_path)
    gold = tmp_path / "gold" / "A01.json"
    fields = json.loads(gold.read_text(encoding="utf8"))
    fields["expected"][0]["revenue"] = 0
    gold.write_text(json.dumps(fields))
    manifest = tmp_path / "manifest.json"
    change = json.loads(manifest.read_text(encoding="utf8"))
    change["files"] = hashes(tmp_path)
    manifest.write_text(json.dumps(change))
    with pytest.raises(ValueError):
        load(tmp_path)


def test_release_status_surfaces_gaps(tmp_path):
    from benchmarks.execution.cli import offline

    summary = offline(tmp_path)
    assert summary["ready_for_p1"] is False
    coverage = json.loads((tmp_path / "coverage.json").read_text(encoding="utf8"))
    assert len(coverage) == 25 and coverage["query_market_data"] == "synthetic"
    assert coverage["select_etf"] == "catalog_only"
    assert len((tmp_path / "schedule.json").read_text(encoding="utf8")) > 0
    assert (
        len(json.loads((tmp_path / "pending_sources.json").read_text(encoding="utf8")))
        == 20
    )
    assert (tmp_path / "reports" / "comparison.md").exists()


def test_semantic_input_omits_decoy_identity_and_cannot_change_rule():
    from benchmarks.execution.review import adjudicate, prepare_judge

    checks = [
        dict(check_id="x", verdict="fail"),
        dict(check_id="y", verdict="uncertain", requirement="财务口径一致"),
    ]
    evidence = {"ev1": "归母净利润", "ev2": "other"}
    p = prepare_judge(checks, evidence, ["ev1"], "核对财务口径")
    assert "ev2" not in p["evidence"] and [j["check_id"] for j in p["items"]] == ["y"]
    bogus = [dict(check_id="x", verdict="pass", reason="ok", evidence_ids=["ev1"])]
    assert adjudicate(checks, bogus, p["evidence"]) == checks
