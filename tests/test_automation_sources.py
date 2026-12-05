from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from finance_multiagent.core.domain import DomainError


def stamp(value):
    return datetime.fromisoformat("2026-11-30T" + value + "+08:00")


def test_market_calendar_holiday_lunch_close():
    from finance_multiagent.automation.automation_rules import market_window

    assert market_window("price_alert", stamp("10:01:00")) is None
    assert market_window("price_alert", stamp("12:00:00"))
    assert market_window("close_summary", stamp("14:59:00"))
    assert market_window("close_summary", stamp("15:00:00")) is None
    assert market_window(
        "price_alert", datetime.fromisoformat("2026-10-01T10:01:00+08:00")
    )


def test_threshold_crossing_requires_fresh_quote_and_matching_symbol():
    from finance_multiagent.automation.automation_rules import quote_result

    rule = {
        "symbol": "600519.SH",
        "metric": "change_pct",
        "operator": "gte",
        "threshold": 5,
    }
    raw = {
        "symbol": "600519.SH",
        "timestamp": stamp("10:00:00").isoformat(),
        "change_pct": 5,
    }

    def check(data, state):
        return quote_result("price_alert", rule, data, stamp("10:01:00"), state)

    result, state, notify = check(raw, {})
    assert notify and "5" in result["body"]
    assert not check(raw, state)[2]
    _, unchanged, notify = check(
        {**raw, "timestamp": stamp("09:59:55").isoformat(), "change_pct": 3}, state
    )
    assert not notify and unchanged == state
    _, state, notify = check(
        {**raw, "timestamp": stamp("10:00:10").isoformat(), "change_pct": 3}, state
    )
    assert (
        not notify
        and check({**raw, "timestamp": stamp("10:00:20").isoformat()}, state)[2]
    )
    assert not quote_result(
        "price_alert", {**rule, "operator": "gt"}, raw, stamp("10:01:00"), {}
    )[2]
    for changed in [
        {"timestamp": stamp("09:40:00").isoformat()},
        {"symbol": "000001.SZ"},
        {"change_pct": None},
    ]:
        with pytest.raises(DomainError):
            check({**raw, **changed}, {})


def test_daily_close_selects_correct_bar_and_requires_session_date():
    from finance_multiagent.automation.automation_rules import quote_result

    rule = {"symbol": "600519.SH"}
    raw = {
        "data": {
            "thscode": "600519.SH",
            "item": [
                {"date_ms": 1795968000000, "close_price": 1465.50},
                {"date_ms": 1795708800000, "close_price": 1472.36},
            ],
        }
    }
    result, _, notify = quote_result("close_summary", rule, raw, stamp("16:00:00"), {})
    assert notify and "1465.5" in result["body"]
    raw["data"]["item"].pop(0)
    with pytest.raises(DomainError):
        quote_result("close_summary", rule, raw, stamp("16:00:00"), {})


def test_gateway_response_time_cannot_certify_an_undated_stock_quote():
    from finance_multiagent.automation.automation_rules import quote_result

    rule = {"symbol": "600519.SH", "metric": "price", "operator": "gt", "threshold": 10}
    raw = {
        "data": {
            "timestamp": stamp("10:00:00").timestamp() * 1000,
            "item": [{"thscode": "600519.SH", "last_price": 12}],
        }
    }
    with pytest.raises(DomainError):
        quote_result("price_alert", rule, raw, stamp("10:00:00"), {})


def test_news_keyword_deduplication_and_window():
    from finance_multiagent.automation.automation_rules import news_result

    item = {
        "id": "event1",
        "title": "芯片新公告",
        "published_at": stamp("09:15:00").isoformat(),
    }
    other = {"id": "other", "title": "天气", "published_at": item["published_at"]}
    old = {
        **item,
        "id": "old",
        "published_at": (stamp("09:15:00") - timedelta(days=4)).isoformat(),
    }
    feed = {"items": [old, other, item, item]}
    result, state, notify = news_result(
        "important_news", {"keywords": ["芯片"]}, feed, stamp("10:00:00"), {}
    )
    assert notify and len(result["items"]) == 1 and result["items"][0]["id"] == "event1"
    assert not news_result(
        "important_news", {"keywords": ["芯片"]}, feed, stamp("10:01:00"), state
    )[2]
    with pytest.raises(DomainError):
        news_result("daily_news", {}, {"error": "offline"}, stamp("10:00:00"), {})


def test_budget_for_two_scheduler_runs_is_independent():
    from finance_multiagent.governance.budget import ModelBudget

    ws, job1, job2 = uuid4(), uuid4(), uuid4()
    a = ModelBudget(ws, "automation", job_id=job1)
    b = ModelBudget(ws, "automation", job_id=job2)
    assert a.scope != b.scope and "job_id" in str(a.ledger_scope)


def test_stale_quote_failure_keeps_the_provenance_id(monkeypatch):
    from finance_multiagent.automation import automation_rules as rules

    at = stamp("10:01:00")
    monkeypatch.setattr(rules, "now", lambda: at)
    monkeypatch.setattr(
        rules, "_source", lambda *_: {"tool": "feed::get_quote", "input_schema": {}}
    )
    monkeypatch.setattr(
        rules.McpRegistry,
        "call",
        lambda *args, **kw: {
            "raw_result": {
                "symbol": "600519.SH",
                "price": 21,
                "timestamp": stamp("09:48:00").isoformat(),
            },
            "provenance_id": "prv_fixture",
            "fetched_at": at.isoformat(),
            "as_of": None,
        },
    )
    with pytest.raises(DomainError) as exc:
        rules.evaluate_rule(
            None,
            workspace_id=uuid4(),
            run_id=uuid4(),
            kind="price_alert",
            rule={
                "tool": "feed::get_quote",
                "symbol": "600519.SH",
                "metric": "price",
                "operator": "gt",
                "threshold": 20,
            },
            instructions="",
            scheduled_at=at,
            timezone="Asia/Shanghai",
            state={},
        )
    assert exc.value.details["sources"][0]["provenance_id"] == "prv_fixture"


def test_tools_for_recurring_tasks_must_identify_read_operations():
    from finance_multiagent.automation.automation_rules import _kinds

    assert not _kinds({"name": "subscribe_news"})
    assert not _kinds({"name": "get_a_share_auction_snapshot"})
    assert _kinds({"name": "get_a_share_prices_snapshot"}) == ("price_alert",)
    assert _kinds({"name": "news.search"}) == ("daily_news", "important_news")
