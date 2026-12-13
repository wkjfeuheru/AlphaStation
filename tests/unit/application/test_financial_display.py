"""A verified financial cell can be displayed without weakening its evidence scope."""
import pytest

from finance_multiagent.application.delivery.results.quality import ResultBody, checks


FIELD = "收盘价_不复权[20251231]"
PRICE = "示例公司（601318.SH）2025-12-31 的不复权收盘价为 68.4 元"
CAPTION = PRICE + "（人民币，单位为元）。数据来自问财返回的“" + FIELD + "”字段。"


def audit(summary=CAPTION, section=None, *, original=FIELD, links=True, missing=False):
    body = ResultBody.model_validate({
        "summary": summary,
        "claims": [{"key": "close", "kind": "fact", "text": PRICE.replace(" 的", " ") + "。",
                    "value": "68.4", "value_field": "close_raw_20251231", "subject": "601318.SH",
                    "unit": "元", "currency": "CNY", "period": "2025-12-31", "evidence": ["ev"]}],
        "sections": [{"title": "查询结果", "text": section or PRICE + "。字段名为“" + FIELD + "”。",
                      "claim_keys": ["close"] if links else []}],
        "disclosures": {"data_cutoff": "2025-12-31"},
    })
    cell = dict(metric="close", adjustment="raw", field_id="close_raw_20251231",
                subject="601318.SH", unit="元", currency="CNY", period="2025-12-31", value="68.4",
                missing=["ambiguous"] if missing else [], mapping_rule="iwencai.cell.v1", original_field=original)
    evidence = {"ev": {"locator": {"row": 0}, "value": {original: 68.4},
                       "financial_facts": {"close_raw_20251231": cell}}}
    return [check for check in checks(body, evidence, {}, require_fact=True) if check["outcome"] != "passed"]


def test_price_with_source_field_and_redundant_unit():
    assert audit() == []


@pytest.mark.parametrize("before,after", [
    ("68.4", "68.5"), ("601318.SH", "600519.SH"), ("2025-12-31", "2025-12-30"),
    ("不复权收盘价", "前复权收盘价"), ("收盘价为", "开盘价为"),
    ("人民币", "美元"), ("单位为元", "单位为万元"), ("68.4 元", "68.4 万元"),
    ("20251231", "20251230"), (FIELD, "开盘价_不复权[20251231]"),
    ("字段。", "字段。另一个价格为 20251231 元。"),
])
def test_display_rejects_changed_fact_or_unrelated_number(before, after):
    assert audit(CAPTION.replace(before, after))


def test_field_identifier_needs_local_verified_evidence():
    assert audit(links=False)
    assert audit(original="收盘价_前复权[20251231]")
    assert audit(missing=True)
    assert audit(section="数值为“" + FIELD + "”元。")
