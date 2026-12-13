import pytest
from finance_multiagent.shared.errors import DomainError


def test_report_compiles_only_bound_numbers():
    from finance_multiagent.application.delivery.reports.reports import compile_report
    from finance_multiagent.application.delivery.reports.reports import SECTIONS
    from finance_multiagent.application.delivery.reports.reports import LIMITATIONS

    fact = {"fact_id": "close", "value": "18.42", "unit": "元", "request_id": "req_sample"}
    md = "\n".join(
        "## " + title + "\n" + LIMITATIONS[title] for title in SECTIONS
    )
    result = compile_report(md + "\n{{fact:close}}", [fact])
    assert "18.42元" in result["markdown"]
    assert result["claims"][0]["fact_ids"] == ["close"]
    for extra in ("盈利 16 元", "{{fact:unknown}}"):
        with pytest.raises(DomainError):
            compile_report(md + extra, [fact])


def test_d3_valuation_gap_and_numeric_reconciliation():
    from finance_multiagent.application.delivery.reports.reports import evaluate
    from finance_multiagent.application.delivery.reports.reports import compile_report
    from finance_multiagent.application.delivery.reports.reports import SECTIONS
    from finance_multiagent.application.delivery.reports.reports import GAP
    from finance_multiagent.application.delivery.reports.reports import LIMITATIONS

    md = "\n".join(f"## {s}\n" + LIMITATIONS[s] for s in SECTIONS)
    f = {"fact_id": "eps", "value": "2.3", "unit": "元", "request_id": "req_1"}
    doc = compile_report(md + "\n{{fact:eps}}", [f])
    assert evaluate(doc, [f], {"req_1"}, None)["passed"]
    doc["claims"][0]["value"] = "3"
    assert not evaluate(doc, [f], {"req_1"}, None)["checks"]["tie_out"]["ok"]
    bad = compile_report(md.replace(GAP, "估值明显低于同业。{{cite:eps}}"), [f])
    assert not evaluate(bad, [f], {"req_1"}, None)["checks"]["report_qc"]["ok"]


def test_approval_api_registered():
    from finance_multiagent.composition.web import app

    paths = app.openapi()["paths"]
    assert "/api/v1/approvals/{approval_id}/decision" in paths


def test_annual_multiple_uses_same_company_and_disclosed_annual_eps():
    from finance_multiagent.application.delivery.reports.evidence import annual_multiple

    price = {
        "fact_id": "price",
        "metric": "last_price",
        "value": "12",
        "unit": "元",
        "as_of": "2026-05-05",
        "ticker": "600519.SH",
        "currency": "CNY",
        "request_id": "req_price",
    }
    eps = {
        **price,
        "fact_id": "earnings",
        "metric": "basic_eps",
        "value": "3",
        "unit": "元/股",
        "request_id": "req_eps",
        "period": "FY",
    }
    result, model = annual_multiple([price, eps])
    assert result[0]["value"] == "4" and model["fact_ids"] == [result[0]["fact_id"]]
    for invalid in (dict(eps, ticker="000001.SZ"), dict(eps, period="Q1"), dict(eps, value="-1")):
        result, model = annual_multiple([price, invalid])
        assert not result and not model["fact_ids"]


def test_review_cannot_pass_high_severity_or_change_version():
    from finance_multiagent.application.delivery.reports.workflow import check_review

    sub = {"draft": {"artifact_id": "art_a", "version": 1, "content_hash": "sha256:aaa"}}
    finding = {
        "finding_id": "rv_1",
        "aspect": "fact",
        "severity": "high",
        "reason": "数字有冲突",
        "suggested_action": "复核来源",
        "target_section": "财务分析",
        "evidence_refs": ["art_a"],
    }
    passed = check_review({"status": "pass", "findings": []}, sub)
    assert passed["artifact_id"] == "art_a" and passed["artifact_version"] == 1
    note = {**finding, "severity": "medium"}
    assert check_review({"status": "pass_with_notes", "findings": [note]}, sub)["findings"] == [note]
    with pytest.raises(DomainError):
        check_review({"status": "pass_with_notes", "findings": [finding]}, sub)
    with pytest.raises(DomainError):
        check_review({"status": "pass", "artifact_version": 2, "findings": []}, sub)
    assert (
        check_review({"status": "request_revision", "findings": [finding]}, sub)["content_hash"] == "sha256:aaa"
    )


def test_date_field_cannot_cite_currency_and_ratio_order_is_checked():
    from finance_multiagent.application.delivery.reports.reports import compile_report
    from finance_multiagent.application.delivery.reports.evidence import statement_ratios

    source = {
        "unit": "元",
        "request_id": "req_a",
        "as_of": "2026-04-17",
        "period_end_ms": 1767110400000,
        "ticker": "600519.SH",
    }
    profit = dict(source, fact_id="net", metric="net_profit", value="100")
    parent = dict(source, fact_id="parent", metric="parent_holder_net_profit", value="90")
    assert statement_ratios([profit, parent])[0]["value"] == "90.0000"
    with pytest.raises(DomainError):
        compile_report("披露日：{{fact:net}}", [profit])


def test_structured_verdict_is_not_an_artifact_port():
    from finance_multiagent.application.research.execution import is_artifact_reference

    ref = {"artifact_id": "art_a", "content_hash": "sha256:aaa", "version": 1}
    assert is_artifact_reference(ref)
    assert not is_artifact_reference({**ref, "passed": True, "checks": []})


def test_printed_methods_follow_the_frozen_claims():
    from finance_multiagent.application.delivery.reports.evidence import method_notes

    facts = [{"fact_id": "a", "metric": "gross_margin_pct"}, {"fact_id": "b", "metric": "static_pe"}]
    result = method_notes(facts, [{"fact_ids": ["a"]}])
    assert "营业收入减营业成本" in result and "市盈率" not in result
