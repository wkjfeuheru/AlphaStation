"""Conservative cache windows for reviewed read-only data sources."""
from datetime import timedelta
import re

from finance_multiagent.shared.serialization import SHANGHAI

WINDOWS = {"snapshot": 5, "bar": 10, "history": 86400, "adjusted": 3600,
           "financial": 21600, "profile": 86400, "news": 60}
LIVE = re.compile(r"最新|实时|重新取数|刷新|最近(?:一|1)?个?交易日|last(?:est)?\b|latest|real.?time|最近一日|刚刚", re.I)


def window(name, params, stamp, *, fresh=False):
    """Return kind and absolute cutoff. Unknown/relative history never gets a daily TTL."""
    query = str(params.get("query", ""))
    if fresh or LIVE.search(query):
        return None, None
    if name in {"search_announcements", "search_news", "search_reports"}:
        return "news", None
    if name == "query_basicinfo_data":
        return "profile", None
    if name == "query_finance_data":
        if re.search(r"股价|现价|涨跌|成交量|行情|分时", query):
            return None, None
        return "financial", None
    if name not in {"query_market_data", "query_index_data"}:
        return None, None
    from .measurements import dates
    current = stamp.astimezone(SHANGHAI)
    day = current.date().isoformat()
    periods = dates(query) | dates(str(params.get("trade_date") or params.get("date") or params.get("as_of") or ""))
    if periods and max(periods) < day and not re.search(r"至今|以来|近|今日|今天|本周|当前|昨日|最近|现在|滚动", query):
        if re.search(r"收盘价|开盘价|最高价|最低价|成交量|成交额|[Kk]线|close|open", query):
            return ("adjusted" if re.search(r"前复权|后复权", query) else "history"), None
    # A short intraday window only needs a known upper bound, never infer a trading day.
    for start, end in [((9, 30), (11, 30)), ((13, 0), (15, 0))]:
        begin = current.replace(hour=start[0], minute=start[1], second=0, microsecond=0)
        stop = current.replace(hour=end[0], minute=end[1], second=0, microsecond=0)
        if begin <= current < stop and current.weekday() < 5:
            if re.search(r"[Kk]线|分钟|分时", query):
                return "bar", min(stop, current.replace(second=0, microsecond=0) + timedelta(minutes=1))
            if re.search(r"股价|行情|现价|成交|报价|涨跌|开盘价|收盘价", query):
                return "snapshot", stop
    return None, None


def expiry(kind, cutoff, fetched, policy, retention):
    expires = fetched + timedelta(seconds=min(WINDOWS[kind], policy.use["ttl_seconds"]))
    return min(expires, policy.valid_until, retention, cutoff or expires)


def supported(tool):
    return tool in {"query_market_data", "query_index_data", "query_finance_data", "query_basicinfo_data",
                    "search_announcements", "search_news", "search_reports"}
