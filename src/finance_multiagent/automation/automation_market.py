"""A-share trading sessions and evidence-based alert evaluation."""

from datetime import UTC, datetime, timedelta
from math import isfinite
from operator import ge, gt, le, lt
from zoneinfo import ZoneInfo

from ..core.domain import DomainError

SHANGHAI = ZoneInfo("Asia/Shanghai")
COMPARISONS = {"gte": ge, "gt": gt, "lte": le, "lt": lt}


def market_window(kind, at):
    import exchange_calendars as calendars

    try:
        day = at.astimezone(SHANGHAI).date().isoformat()
        calendar = calendars.get_calendar("XSHG")
        if not calendar.is_session(day):
            return "非交易日"
        if kind == "close_summary":
            return None if at >= calendar.session_close(day) else "尚未收盘"
        minute = at.replace(second=0, microsecond=0)
        return None if calendar.is_open_on_minute(minute) else "非连续交易时段"
    except (ValueError, IndexError, OverflowError) as exc:
        raise DomainError("upstream_unavailable", "该日期缺少沪深交易日历") from exc


def timestamp(value):
    try:
        if isinstance(value, (float, int)) and not isinstance(value, bool):
            return datetime.fromtimestamp(
                value / 1000 if value > 100_000_000_000 else value, UTC
            )
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is not None:
            return parsed
    except (ValueError, OSError, OverflowError):
        pass
    raise DomainError("upstream_unavailable", "来源缺少明确时区的有效市场或发布时间")


def number(value):
    if value is not None and not isinstance(value, bool):
        try:
            parsed = float(value)
            if isfinite(parsed):
                return parsed
        except (ValueError, TypeError, OverflowError):
            pass
    raise DomainError("upstream_unavailable", "行情源缺少有效数值")


def normalized_symbol(value):
    return str(value or "").upper().strip()


def quote_result(kind, rule, raw, at, state):
    symbol = rule["symbol"]
    data = raw.get("data", raw) if isinstance(raw, dict) else {}
    if not isinstance(data, dict):
        raise DomainError("upstream_unavailable", "行情来源结构无效")
    items = data.get("item", data.get("items", [data]))
    if not isinstance(items, list):
        raise DomainError("upstream_unavailable", "行情记录结构无效")
    rows = [
        item
        for item in items
        if isinstance(item, dict)
        and normalized_symbol(
            item.get("thscode")
            or item.get("symbol")
            or data.get("thscode")
            or data.get("symbol")
        )
        == symbol
    ]
    if kind == "close_summary":
        return _closing(symbol, rows, at, state)
    if len(rows) != 1:
        raise DomainError("upstream_unavailable", "未找到标的的唯一行情快照")
    row = rows[0]
    observed = timestamp(
        row.get("quote_time")
        or row.get("timestamp")
        or row.get("as_of")
        or data.get("quote_time")
    )
    if (
        observed > at + timedelta(seconds=15)
        or at - observed > timedelta(minutes=2)
        or market_window(kind, observed)
    ):
        raise DomainError(
            "upstream_unavailable", "行情时间超出本次交易时段或新鲜度窗口"
        )
    metric = rule["metric"]
    key = "last_price" if metric == "price" else "price_change_ratio_pct"
    value = number(row.get(key, row.get(metric)))
    threshold = rule["threshold"]
    hit = COMPARISONS[rule["operator"]](value, threshold)
    trading_date = observed.astimezone(SHANGHAI).date().isoformat()
    previously_hit = (
        state.get("hit") and state.get("session", trading_date) == trading_date
    )
    label, unit = ("价格", " 元") if metric == "price" else ("涨跌幅", "%")
    result = {
        "title": f"{symbol} 行情提醒",
        "body": f"{symbol} {label} {value:g}{unit}，监控阈值 {threshold:g}{unit}。",
        "as_of": observed.isoformat(),
    }
    if state.get("observed_at") and observed <= timestamp(state["observed_at"]):
        result["body"] += " 本次未收到更新的市场报价。"
        return result, state, False
    return (
        result,
        {"hit": hit, "session": trading_date, "observed_at": observed.isoformat()},
        bool(hit and not previously_hit),
    )


def _closing(symbol, rows, at, state):
    day = at.astimezone(SHANGHAI).date()
    for bar in rows:
        date = bar.get("date_ms") or bar.get("trade_date") or bar.get("date")
        if isinstance(date, str) and len(date) == 10:
            date = date + "T00:00:00+08:00"
        if not date or timestamp(date).astimezone(SHANGHAI).date() != day:
            continue
        close = number(bar.get("close_price", bar.get("close")))
        details = [f"{symbol} 收盘价 {close:g} 元"]
        for key, label in (
            ("open_price", "开盘"),
            ("high_price", "最高"),
            ("low_price", "最低"),
        ):
            if bar.get(key) is not None:
                details.append(f"{label} {number(bar[key]):g} 元")
        return (
            {
                "title": f"{symbol} 收盘总结",
                "body": "，".join(details) + "。",
                "as_of": day.isoformat(),
            },
            state,
            True,
        )
    raise DomainError("upstream_unavailable", "行情源缺少该交易日已收盘的日线")
