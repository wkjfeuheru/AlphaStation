from datetime import datetime, timedelta
from types import SimpleNamespace

from finance_multiagent.application.sources.cache_policy import expiry, window
from finance_multiagent.shared.serialization import SHANGHAI


def test_intraday_cutoffs_and_forced_refresh():
    clock = datetime(2026, 1, 5, 11, 29, 58, tzinfo=SHANGHAI)
    def query(text, **kw):
        return window("query_market_data", {"query": text}, clock, **kw)
    assert query("最新股价")[0] is None
    assert query("历史股价", fresh=True)[0] is None
    assert query("股票代码")[0] is None
    assert query("2025-12-31 收盘价")[0] == "history"
    assert query("2025-12-31 收盘价_前复权")[0] == "adjusted"
    kind, cutoff = query("5分钟K线")
    assert kind == "bar" and cutoff == clock + timedelta(seconds=2)
    policy = SimpleNamespace(use={"ttl_seconds":60}, valid_until=clock+timedelta(days=1))
    assert expiry(kind, cutoff, clock, policy, policy.valid_until) == cutoff
    assert expiry("financial", None, clock, policy, clock + timedelta(seconds=9)) == clock+timedelta(seconds=9)
    policy.use["ttl_seconds"] = 0
    assert expiry("financial", None, clock, policy, policy.valid_until) == clock
