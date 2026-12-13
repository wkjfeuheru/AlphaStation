"""Versioned, source-addressable cells for reviewed Iwencai numeric columns."""
from decimal import Decimal, InvalidOperation, localcontext
import re

from finance_multiagent.application.finance.profit_comparison import MEASURES, SCALES

LABELS = {
    "close": ("收盘价", "close"), "open": ("开盘价", "open"), "high": ("最高价", "high"),
    "low": ("最低价", "low"), "price": ("最新价", "最新股价", "现价", "price"),
    "volume": ("成交量", "volume"), "turnover": ("成交额", "turnover"),
    "revenue": ("营业收入", "营收", "revenue"), "roe": ("净资产收益率", "ROE"),
    "debt_ratio": ("资产负债率",), "operating_cashflow": ("经营活动产生的现金流量净额", "经营现金流"),
    **{k: tuple(sorted(v, key=lambda s:(len(s),s))) for k, v in MEASURES.items()},
}
for _metric in ("revenue", *MEASURES):
    LABELS[_metric+"_yoy"] = tuple(x+"同比增长率" for x in LABELS[_metric])
ALIASES = {v: k for k, vs in LABELS.items() for v in (*vs, k)}
ADJUSTMENTS = {"不复权":"raw", "前复权":"qfq", "后复权":"hfq"}
PRICES = {"close", "open", "high", "low", "price"}
TOOLS = {"query_market_data", "query_index_data", "query_finance_data"}
RULE = "iwencai.cell.v1"


def columns(raw):
    source = raw.get("columns")
    if source is None and isinstance(raw.get("data"), dict):
        source = raw["data"].get("columns")
    result = {}
    for col in source if isinstance(source, list) else []:
        if isinstance(col, dict) and isinstance(col.get("key"), str):
            key = col["key"]
            result[key] = col if key not in result else None
    return result


def metric(label):
    if not isinstance(label, str):
        return None
    base = re.sub(r"\[\d{4}[-/]?\d{2}[-/]?\d{2}\]$", "", label)
    base = re.sub(r"[:：_](?:前复权|后复权|不复权|合并报表|母公司报表)$", "", base)
    return ALIASES.get(base)


def _number(value, unit):
    text = str(value).strip()
    if unit == "%":
        text = text.removesuffix("%")
    if not re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?(?:[eE][+-]?\d{1,3})?", text) or len(text) > 100:
        return None
    try:
        amount = Decimal(text.replace(",", ""))
        if not amount.is_finite() or abs(amount.adjusted()) > 60:
            return None
        with localcontext() as ctx:
            ctx.prec = 128
            return format(amount * SCALES.get(unit, 1), "f")
    except InvalidOperation:
        return None


def cells(row, cols, pointer):
    from .measurements import dates
    from .iwencai import pointer_part
    subjects = {str(row[k]).strip() for k in ("股票代码","证券代码","代码","symbol","ticker","subject") if row.get(k)}
    subject = next(iter(subjects)) if len(subjects) == 1 else None
    facts = {}
    for field, raw in row.items():
        col = cols.get(field, {})
        label = (col or {}).get("index_name") or field
        if not isinstance(label, str):
            continue
        name = metric(label) or metric(field)
        if not name:
            continue
        faults = []
        if col is None or (metric(field) and metric(field) != name):
            faults.append("column_conflict")
        col = col or {}
        if not subject:
            faults.append("subject")
        tagged = dates(field) | dates(str(col.get("timestamp", "")))
        date_keys = (("交易日期","交易时间","trade_date","trade_time","timestamp","observed_at")
                     if name in PRICES | {"volume","turnover"} else ("period","report_period","报告期"))
        reported = set().union(*(dates(str(row.get(k,""))) for k in date_keys))
        periods = tagged or reported
        period = next(iter(periods)) if len(periods) == 1 else None
        if not period or (col.get("timestamp") and not dates(str(col["timestamp"]))):
            faults.append("period")
        adj = {v for k,v in ADJUSTMENTS.items() if k in str(label) or k in field}
        if len(adj)>1:
            faults.append("adjustment_conflict")
        adjustment = next(iter(adj)) if len(adj)==1 else None
        if name in PRICES - {"price"} and not adjustment:
            faults.append("adjustment")
        unit = col.get("unit") or row.get("unit")
        if col.get("unit") and row.get("unit") and col["unit"] != row["unit"]:
            faults.append("unit_conflict")
        allowed = ({"元","元/股","港元","美元","点"} if name in PRICES else
                   {"股","手"} if name=="volume" else {"%"} if name in {"roe","debt_ratio"} or name.endswith("_yoy")
                   else set(SCALES) | {"港元","美元"})
        if not isinstance(unit,str) or unit not in allowed:
            faults.append("unit")
            unit = None
        currency = col.get("currency") or row.get("currency")
        if col.get("currency") and row.get("currency") and col["currency"] != row["currency"]:
            faults.append("currency_conflict")
        if currency and (not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)):
            faults.append("currency")
            currency = None
        inferred = {"港元":"HKD","美元":"USD"}.get(unit)
        if unit in {*SCALES, "元/股"} and re.fullmatch(r"(?:[036]\d{5}\.(?:SH|SZ)|\d{6}\.BJ)", subject or ""):
            inferred = "CNY"
        if currency and inferred and currency != inferred:
            faults.append("currency_conflict")
        currency = currency or inferred
        if unit in {*SCALES, "元/股"} and not currency:
            faults.append("currency")
        value = _number(raw, unit)
        if value is None:
            faults.append("value")
        consolidation = col.get("consolidation")
        for tag, scope in [("合并报表","consolidated"),("母公司报表","parent")]:
            if tag in str(label):
                if consolidation and consolidation != scope:
                    faults.append("consolidation_conflict")
                consolidation = scope
        key = "_".join(x for x in (name, adjustment, (period or "").replace("-", "")) if x)
        if key in facts:
            facts[key]["missing"].append("ambiguous_field")
            continue
        facts[key] = dict(field_id=key, subject=subject, metric=name, period=period, currency=currency,
                          unit="元" if unit in SCALES else unit, value=value, adjustment=adjustment,
                          original_field=field, original_unit=unit, original_value=raw, label=label,
                          json_pointer=pointer+"/"+pointer_part(field), mapping_rule=RULE,
                          revision=col.get("revision"), consolidation=consolidation, window=col.get("window"),
                          accounting_basis=col.get("accounting_basis"), missing=faults)
    return facts


def preview(items, refs, limit=16):
    result = []
    for item, ref in zip(items, refs):
        for cell in item.get("financial_facts", {}).values():
            if cell["missing"] or len(cell["label"]) > 128 or len(cell["subject"]) > 120:
                continue
            result.append({"evidence_ref":ref, **{key:cell[key] for key in
                ("field_id","subject","metric","period","unit","value","currency","label","adjustment")}})
            if len(result) >= limit:
                return result
    return result


def wording_matches(text, cell):
    # Longest alias wins, e.g. 扣非归母净利润 cannot validate a 净利润 claim.
    matches = {ALIASES[m.group()] for m in METRIC_WORDS.finditer(text)}
    if matches != {cell["metric"]}:
        return False
    labels = {v for k, v in ADJUSTMENTS.items() if k in text}
    return labels == {cell["adjustment"]} if cell["adjustment"] in {"qfq","hfq"} else (
        not labels or labels == {cell["adjustment"]})


METRIC_WORDS = re.compile("|".join(re.escape(k) for k in sorted(ALIASES, key=len, reverse=True)))
