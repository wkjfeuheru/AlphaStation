"""Discovery uses only the request and the current authorized catalog."""

from types import SimpleNamespace

import pytest

from finance_multiagent.harness.tools.adapter import CallableTool
from finance_multiagent.harness.tools.catalog import DynamicTools
from finance_multiagent.harness.tools.registry import model_name


def tool(name, description=""):
    return CallableTool(name, description, {"type": "object"}, lambda _: None)


def context(source):
    return SimpleNamespace(
        run=SimpleNamespace(
            allowed_tools={model_name(t.name) for t in source}, denied_tools=set()
        )
    )


@pytest.mark.parametrize(
    "text,wanted",
    [
        ("查茅台近三年归母净利润", "query_finance_data"),
        ("query 财务数据 查询 总负债", "query_finance_data"),
        ("资产总计与负债合计", "query_finance_data"),
        ("财务数据查询 证券代码 营收", "query_finance_data"),
        ("上市公司公告检索", "search_announcements"),
        ("过去一个月的股票收盘价", "query_market_data"),
        ("revenue and net profit", "query_finance_data"),
    ],
)
def test_financial_discovery(text, wanted):
    from finance_multiagent.application.sources.discovery import search_hints
    from finance_multiagent.application.sources.iwencai import TOOLS

    source = [
        tool("iwencai::" + name, item["description"]) for name, item in TOOLS.items()
    ]
    catalog = DynamicTools(lambda: source, search_hints=search_hints)
    rows = catalog.search({"query": text}, context(source)).content
    assert rows[0]["name"] == "iwencai__" + wanted
    assert rows[0]["loaded"]
    assert len(rows) <= 5


def test_discovery_caps_directory_and_does_not_load_noise():
    source = [tool(f"query_{i:02}", "共同指标" * 100) for i in range(30)]
    catalog = DynamicTools(lambda: source)
    for text in ("", "unknown", "query", "查询 数据"):
        rows = catalog.search({"query": text}, context(source)).content
        assert len(rows) <= 3 and all(len(row["description"]) <= 80 for row in rows)
        assert not catalog.loaded
    assert len(catalog.search({"query": "共同指标"}, context(source)).content) == 5
    assert catalog.search({"query": "query_29"}, context(source)).content[0]["loaded"]


@pytest.mark.parametrize(
    "text",
    [
        "市盈率的定义是什么？",
        "营业收入和净利润有什么区别",
        "什么是归母净利润？",
        "记住贵州茅台，暂不查询其营业收入",
        "禁止联网，解释收盘价",
        "读取工作区外文件",
        "",
    ],
)
def test_no_preload_for_non_requests(text):
    from finance_multiagent.application.sources.discovery import preferred_tools

    assert preferred_tools(text, {"query_finance_data", "query_market_data"}) == ()


def test_revoked_preload_cannot_leave_a_stale_grant():
    import asyncio

    source = [tool("query_finance_data")]
    catalog = DynamicTools(
        lambda: source,
        preload_tools=("query_finance_data",),
        on_load=lambda _: {"error": "permission_denied"},
    )
    state = {
        "capability_state": {
            "tool_catalog": {"loaded_tools": {"query_finance_data": "old"}}
        }
    }
    assert asyncio.run(catalog.before_model(state, context(source))) == {
        "loaded_tools": {}
    }
    assert not catalog.visible()


def test_preload_from_current_turn_only_and_no_grant_expansion():
    from finance_multiagent.application.sources.discovery import preferred_tools

    names = {"iwencai__query_finance_data", "search_announcements", "query_market_data"}
    assert preferred_tools("查询上轮公司2025年的总负债", names) == (
        "iwencai__query_finance_data",
    )
    assert preferred_tools("找出2025年公司公告的首条标题", names) == (
        "search_announcements",
    )
    assert (
        preferred_tools("查询2025年的归母净利润", {"other__query_finance_data"}) == ()
    )
    assert preferred_tools("查询营收和收盘价", names) == (
        "iwencai__query_finance_data",
        "query_market_data",
    )
