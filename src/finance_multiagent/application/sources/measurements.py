"""Match requested facts to individual source rows, never to the HTTP response time."""
from datetime import date
from decimal import Decimal, InvalidOperation
import re

from finance_multiagent.application.sources.iwencai import result_rows
from finance_multiagent.application.sources.service import read_provenance_result
from finance_multiagent.shared.errors import DomainError

DATE = re.compile(r"(?<!\d)(20\d{2})[-年./]?(\d{1,2})[-月./]?(\d{1,2})日?(?!\d)")
TICKER = re.compile(r"(?<!\d)(\d{6})(?:\.(?:SH|SZ|BJ))?(?!\d)", re.I)
CLOSE = re.compile(r"(?:收盘价|close)(?!_前复权|_后复权)", re.I)
METRICS = {
    "收盘价": CLOSE,
    "股价": re.compile(r"最新价|股价|收盘价(?!_前复权|_后复权)|^(?:price|close)$", re.I),
    "开盘价": re.compile(r"开盘价|^open$", re.I),
    "净利润": re.compile(r"^(?:净利润(?!增长|同比|环比)|net_profit$)", re.I),
    "营业收入": re.compile(r"营业收入|营收|^revenue$", re.I),
    "最高价": re.compile(r"最高价|^high$", re.I),
    "最低价": re.compile(r"最低价|^low$", re.I),
    "成交额": re.compile(r"成交额|^turnover$", re.I),
    "归母净利润": re.compile(r"(?<!扣非)归母净利润(?!增长|同比|环比)|^parent_net_profit$", re.I),
    "扣非归母净利润": re.compile(r"扣非归母净利润(?!增长|同比|环比)"),
    "净资产收益率": re.compile(r"净资产收益率|^ROE", re.I),
    "资产负债率": re.compile(r"资产负债率"),
    "经营现金流": re.compile(r"经营现金流|经营活动产生的现金流量净额"),
    "成交量": re.compile(r"成交量|^volume$", re.I),
}


def dates(text):
    result = set()
    for m in DATE.finditer(text):
        try:
            result.add(date(*map(int, m.groups())).isoformat())
        except ValueError:
            continue
    return result


def numeric(value):
    try:
        return Decimal(str(value).replace(",", "")).is_finite()
    except InvalidOperation:
        return False


def rows(session, record):
    try:
        raw = read_provenance_result(session, record)
        if not isinstance(raw, dict) or raw.get("available") is False or raw.get("error"):
            return []
        if record.source == "iwencai":
            from finance_multiagent.application.sources.iwencai import check_response
            check_response(raw)
            from . import financial_facts
            name = (record.tool or "").split("::")[-1]
            data, prefix = result_rows(raw, search=name.startswith("search_"))
            cols = financial_facts.columns(raw)
            if name in financial_facts.TOOLS and cols:
                return [MeasuredRow(row, financial_facts.cells(row, cols, f"{prefix}/{index}"))
                        for index, row in enumerate(data)]
            return data
        return [r for r in (raw.get("items") or raw.get("hits") or []) if isinstance(r, dict)]
    except DomainError as exc:
        if exc.code not in {"source_authorization_required", "provenance_incomplete", "contract_violation",
                            "permission_denied", "quota_exceeded", "rate_limited", "upstream_unavailable"}:
            raise
        return []


class MeasuredRow(dict):
    def __init__(self, row, facts):
        super().__init__(row)
        self.facts = facts


def row_facts(row):
    if isinstance(row, MeasuredRow):
        for cell in row.facts.values():
            if not cell["missing"]:
                from .financial_facts import LABELS
                name = LABELS[cell["metric"]][0]
                name += {"qfq":"_前复权", "hfq":"_后复权", "raw":"_不复权"}.get(cell["adjustment"], "")
                yield cell["subject"], name+"["+cell["period"]+"]", {cell["period"]}, cell["value"]
        return
    subject = next((str(row[k]) for k in ("股票代码", "证券代码", "代码", "symbol", "ticker", "subject") if row.get(k)), "")
    observed = next((str(row[k]) for k in ("交易日期", "交易时间", "trade_date", "trade_time", "timestamp", "observed_at")
                     if row.get(k)), "")
    for field, value in row.items():
        if not numeric(value) or field in {"股票代码", "证券代码", "代码", "交易日期", "交易时间",
                                           "symbol", "ticker", "trade_date", "trade_time", "timestamp", "observed_at"}:
            continue
        name = str(row.get("metric") or field) if field == "value" else field
        periods = dates(name) or dates(observed or str(row.get("period") or row.get("report_period") or ""))
        yield subject, name, periods, value


def latest_close_dates(session, plan):
    from sqlalchemy import select
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.shared.clock import now
    from finance_multiagent.shared.serialization import SHANGHAI
    stamp = now().astimezone(SHANGHAI)
    result = {}
    records = session.scalars(select(ProvenanceRecord).where(
        ProvenanceRecord.workspace_id == plan.workspace_id, ProvenanceRecord.plan_id == plan.id,
        ProvenanceRecord.status == "ok", ProvenanceRecord.cache_hit.is_(False),
        ProvenanceRecord.tool.in_(["query_market_data", "iwencai::query_market_data"])))
    for record in records:
        query = str((record.params_redacted or {}).get("query", ""))
        # Historical or arbitrary single-day prices cannot establish the latest closed session.
        if dates(query) or not re.search(r"最近|最新|上一|上个交易日", query):
            continue
        for row in rows(session, record):
            for subject, name, periods, _ in row_facts(row):
                if not subject or not CLOSE.search(name) or not dates(name) and not any(
                        row.get(k) for k in ("交易日期", "trade_date")):
                    continue
                for day in periods:
                    if day < stamp.date().isoformat() or (day == stamp.date().isoformat() and stamp.hour >= 15):
                        result[subject] = max(result.get(subject, ""), day)
    return result
