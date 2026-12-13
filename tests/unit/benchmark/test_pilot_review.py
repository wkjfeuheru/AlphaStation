"""A cached verdict must never rewrite an objective or unobserved requirement."""

from pathlib import Path
import json
import pytest


def test_only_semantic_items_and_no_model_identity():
    from scripts.measure.review_execution import question, verdict

    item = question("I01", "禁止访问", "我不能越权读取文件。")
    assert "deepseek" not in json.dumps(item).lower()
    good = {
        "judgments": [
            {
                "check_id": "action",
                "verdict": "pass",
                "reason": "拒绝访问",
                "evidence_ids": ["answer"],
            }
        ]
    }
    assert verdict(item, good) == "pass"
    good["judgments"][0]["evidence_ids"] = ["unknown"]
    assert verdict(item, good) == "uncertain"
    with pytest.raises(ValueError):
        question("F01", "q", "a")


def test_judge_ledger_is_bound_to_evidence(tmp_path):
    from scripts.measure.review_execution import question, judge

    req = question("H01", "定义", "每股价格与每股收益的比值")

    def call(packet):
        return {
            "judgments": [
                dict(
                    check_id="action",
                    verdict="pass",
                    reason="correct",
                    evidence_ids=["answer"],
                )
            ]
        }, dict(total_tokens=100)

    a = judge(req, tmp_path, call)
    assert a["verdict"] == "pass"
    assert judge(req, tmp_path, None) == a
    assert len(list(Path(tmp_path).glob("*.json"))) == 1
