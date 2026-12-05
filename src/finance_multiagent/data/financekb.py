"""Translate supported FinanceKB results without inventing provider metadata."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
import re

from ..core.domain import DomainError
from finance_multiagent.provenance.locators import locates_content
from finance_multiagent.services.task_graph import digest

DOMAINS = {
    "financekb": {"search_research":"data.disclosure", "search_policy":"data.disclosure"},
    "financekb-market": {name:"data.market" for name in (
        "resolve_symbol","get_ohlcv","get_realtime_quote","get_adjustment_factors","get_trading_status")},
    "financekb-fundamentals": {"get_financial_statements":"data.financial", "get_valuation_metrics":"data.financial"},
    "financekb-macro": {"get_macro_indicator":"data.macro"},
    "financekb-news": {"get_filings":"data.disclosure"},
}
MAX_ITEMS = 1000


@dataclass(frozen=True)
class QueryResult:
    status: str
    reason: str | None
    items: list[dict]
    upstream: dict


def supported(source, tool):
    return tool in DOMAINS.get(source, ())


def _text(value, limit=240):
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else None


def _time(record, *keys):
    return next((_text(record[k], 64) for k in keys if _text(record.get(k), 64)), None)


def _document(item):
    loc = {}
    chunk = _text(item.get("chunk_id")) or _text(item.get("id"))
    doc = _text(item.get("doc_id") or item.get("document_id"))
    if chunk and (item.get("chunk_id") or chunk != doc):
        loc["chunk_id"] = chunk
    if doc:
        loc["doc_id"] = doc
    paragraph = item.get("paragraph")
    if type(paragraph) is int and paragraph > 0:
        loc["paragraph"] = paragraph
    start, end = item.get("start_page", item.get("page")), item.get("end_page")
    if type(start) is int and start > 0:
        loc["start_page"] = start
        if type(end) is int and end >= start:
            loc["end_page"] = end
    excerpt = _text(item.get("chunk") or item.get("text") or item.get("content") or item.get("snippet"), 4000)
    origin = _text(item.get("source"))
    version = _text(item.get("doc_version") or item.get("source_version"))
    missing = [name for name, value in (("source_version",version),("origin",origin),
                                        ("locator",locates_content(loc)),("excerpt",excerpt)) if not value]
    return {"kind":"document", "locator":loc, "excerpt":excerpt, "origin":origin,
            "source_version":version, "content_hash":digest(excerpt or ""),
            "upstream_content_hash":_text(item.get("content_hash"),100),
            "period":_time(item,"report_date"), "observed_at":None,
            "published_at":_time(item,"published_at","disclosed_at"), "known_at":_time(item,"known_at"),
            "missing":missing}


def standard_date(value):
    match = re.fullmatch(r"(\d{4})([-/]?)(\d{2})\2(\d{2})", value or "")
    if match:
        try:
            return date(int(match[1]), int(match[3]), int(match[4])).isoformat()
        except ValueError:
            pass
    return value


def normalized_fact(item, period, revision):
    unit = _text(item.get("unit"))
    metric = _text(item.get("metric") or item.get("indicator") or item.get("metric_code"))
    subject = _text(item.get("subject") or item.get("symbol") or item.get("ticker"))
    if not (metric and subject and period and unit):
        return None
    value = str(item.get("value", ""))
    if not re.fullmatch(r"[+-]?\d{1,64}(?:\.\d{1,40})?", value):
        return None
    scale, unit = {"万元":(10000,"元"), "亿元":(100000000,"元")}.get(unit,(1,unit))
    with localcontext() as context:
        context.prec = 128
        converted = format(Decimal(value) * scale, "f")
    return {"subject":subject, "metric":metric, "period":period, "currency":_text(item.get("currency")),
            "consolidation":_text(item.get("consolidation")), "revision":_text(revision), "unit":unit, "value":converted}


def _row(tool, item, index):
    version = _text(item.get("source_version") or item.get("revision") or item.get("version"))
    period = _time(item,"period","report_period","report_date","stat_period")
    published = _time(item,"disclosed_at","published_at","disclosure_date","publish_date")
    known = _time(item,"known_at","available_at")
    original_period = period
    period = standard_date(period)
    conversions = {}
    if period != original_period:
        conversions["period"] = {"original":original_period,"normalized":period,"rule":"iso-date.v1"}
    fact = normalized_fact(item, period, _text(item.get("revision_basis") or item.get("revision")))
    if fact and fact["unit"] != item.get("unit"):
        conversions["value"] = {"original":item.get("value"),"unit":item["unit"],"normalized":fact["value"],
                                "normalized_unit":fact["unit"],"rule":"currency-scale.v1"}
    return {"normalized_fact":fact,"conversions":conversions,"kind":"filing_index" if tool == "get_filings" else "data", "locator":{"row":index},
            "source_version":version, "content_hash":digest(item),
            "origin":_text(item.get("origin")), "period":period,
            "observed_at":_time(item,"observed_at","timestamp","trade_date","trade_time"),
            "published_at":published, "known_at":known,
            "unit":_text(item.get("unit"),32), "currency":_text(item.get("currency"),16),
            "missing":[key for key, value in (("source_version",version),("known_at",known)) if not value]}


def normalize_result(source, tool, raw):
    if not supported(source, tool) or not isinstance(raw, dict):
        raise DomainError("contract_violation", "FinanceKB 返回格式或工具不符合已登记契约")
    provenance = raw.get("provenance") if isinstance(raw.get("provenance"), dict) else {}
    upstream = {"as_of":_time(raw,"as_of"), "snapshot_id":_text(provenance.get("snapshot_id")),
                "content_hash":_text(provenance.get("content_hash"),100),
                "fetched_at":_time(provenance,"fetched_at")}
    if raw.get("available") is False:
        # Only preserve a brief reason. No source data is available on this path.
        return QueryResult("unavailable", _text(raw.get("reason")) or "data_unavailable", [], upstream)
    candidates = raw.get("hits" if source == "financekb" else "items")
    if not isinstance(candidates,list) or any(not isinstance(row,dict) for row in candidates):
        raise DomainError("contract_violation", "FinanceKB 返回缺少已登记的结果列表")
    if len(candidates) > MAX_ITEMS:
        raise DomainError("payload_too_large", "结果超过逐条证据上限，请缩小查询或分批")
    records = [_document(item) if source == "financekb" else _row(tool,item,index)
               for index,item in enumerate(candidates)]
    return QueryResult("ok" if records else "empty", None, records, upstream)
