"""Closed-world P0 fixtures. This client has no access to questions or answers."""

import re
from copy import deepcopy
from dataclasses import dataclass
from uuid import uuid4

from finance_multiagent.application.sources.iwencai import TOOLS, validate_call
from finance_multiagent.shared.errors import DomainError

from .faults import Controller

NAMES = dict(
    zip(
        "600519 000858 000568 600809 002304 000596 603369 600779 300750 000001".split(),
        "贵州茅台 五粮液 泸州老窖 山西汾酒 洋河股份 古井贡酒 今世缘 水井坊 宁德时代 平安银行".split(),
        strict=True,
    )
)
METRICS = {
    "revenue": "营业收入",
    "profit": "归母净利润",
    "adjusted": "扣非归母净利润",
    "cashflow": "经营现金流净额",
    "assets": "总资产",
    "debt": "总负债",
    "close": "收盘价",
}
FIN = "query_finance_data"
MARKET = "query_market_data"
SELECT = "select_astock"
SEARCH = ("search_news", "search_announcements", "search_reports")
COVERED = (FIN, MARKET, SELECT, *SEARCH)
LIMIT = {"type": "string", "maxLength": 6, "pattern": r"^[1-9]\d*$"}


UNITS = {
    field: dict(currency="CNY", unit="元/股" if field == "close" else "元", scale=1)
    for field in METRICS
}
SNAPSHOT_VERSION = "synthetic-cny.1"
UNIT_HINT = "合成快照，金额单位为人民币元，股价为元/股，scale=1。直接使用原值，不按公司规模推断为万元或亿元。"


def definitions(*, legacy=False):
    """Frozen tools/list schema from services/iwencai-mcp/server.mjs."""
    out = []
    for name, entry in TOOLS.items():
        props = {"query": dict(type="string", minLength=1, maxLength=2000)}
        props.update(
            {
                k: LIMIT.copy()
                for k in (["size"] if entry.get("channel") else ["page", "limit"])
            }
        )
        schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "properties": props,
            "required": ["query"],
        }
        out.append(
            dict(
                name=name,
                inputSchema=schema,
                description=entry["description"]
                + (
                    " 数据来源于同花顺问财。"
                    if legacy
                    else " " + UNIT_HINT
                    if name in (FIN, MARKET, SELECT)
                    else " 隔离合成测试目录。"
                ),
            )
        )
    return out


def fixture():
    """Synthetic CNY values for five fiscal years. No market observations."""
    data = {}
    for i, s in enumerate(NAMES):
        data[s] = {}
        for year in range(2021, 2026):
            rev = 1000 + 200 * i + (year - 2024) * [180, -100, 250, 0, 420][i % 5]
            data[s][year] = dict(
                revenue=rev,
                profit=80 + i * 13 + year - 2021,
                adjusted=60 + i * 10 + year - 2021,
                cashflow=130 + 7 * i,
                assets=3000 + i * 300,
                debt=900 + i * 180,
                close=20 + i + year - 2021,
            )
    return data


class CoverageGap(ValueError):
    """Keep uncovered inputs separate from genuine empty results."""


@dataclass(frozen=True)
class Query:
    symbols: tuple
    years: tuple
    metrics: tuple


def parse(tool, params):
    q = params["query"].strip()
    if tool not in COVERED or re.search(
        r"季度|半年|[Qq][1-4]|季报|复权|美元|万元|亿元|营业总收入", q
    ):
        raise CoverageGap("unsupported tool or period/unit")
    if tool == FIN and re.search(
        "同比|环比|毛利率|每股|增长率|市销率|市盈率|市净率|市值|[Rr][Oo][Ee]", q
    ):
        raise CoverageGap("derived metric not supported")
    codes = set(re.findall(r"(?<!\d)\d{6}(?!\d)", q))
    symbols = tuple(s for s, n in NAMES.items() if n in q or s in codes)
    if not symbols or codes - set(NAMES):
        raise CoverageGap("unknown security")
    years = sorted(set(int(v) for v in re.findall(r"(?<!\d)20\d{2}(?!\d)", q)))
    if len(years) == 2 and re.search(r"20\d{2}年?[至到~-]20\d{2}", q):
        years = list(range(years[0], years[-1] + 1))
    if not years or min(years) < 2021 or max(years) > 2025:
        raise CoverageGap("year missing or outside fixture")
    q = q.replace("营收", "营业收入").replace(
        "扣除非经常性损益后的归母净利润", "扣非归母净利润"
    )
    if "扣非归母净利润" in q:
        q = q.replace("扣非归母净利润", "扣非利润")
    fields = tuple(
        k for k, v in METRICS.items() if ("扣非利润" if k == "adjusted" else v) in q
    )
    if tool == SELECT:
        if not re.search("同比(增长率)?(超过|大于|>)10%", q) or years != [2025]:
            raise CoverageGap("screen predicate not supported")
        fields = ("revenue",)
    elif tool in SEARCH:
        fields = ("title",)
    elif (
        not fields
        or (tool == MARKET and fields != ("close",))
        or (tool == FIN and "close" in fields)
    ):
        raise CoverageGap("indicator not supported")
    return Query(symbols, tuple(years), fields)


def complete_receipt(name, args, rows):
    # A partial batch is a successful transport, not a completed data request.
    if not rows or name not in (FIN, MARKET):
        return False
    q = parse(name, args)
    expected = {(s, y) for s in q.symbols for y in q.years}
    return (
        {(r["symbol"], r["year"]) for r in rows} == expected
        and len(rows) == len(expected)
        and all(r.get(k) is not None for r in rows for k in q.metrics)
    )


class FrozenClient:
    def __init__(self, controller=None):
        self.controller = controller or Controller()
        self.data = fixture()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def list_tools(self):
        return definitions()

    def call_tool(self, name, params, *, logical=None):
        defs = self.list_tools()
        validate_call(
            defs,
            [dict(name=d["name"], input_schema=d["inputSchema"]) for d in defs],
            name,
            params,
        )
        if any(int(params[k]) > 100 for k in ("limit", "page", "size") if k in params):
            raise DomainError("invalid_argument", "分页超过上限")
        q = parse(name, params)
        from finance_multiagent.harness.runtime.invocations import tool_call_id

        effect = self.controller.inject(
            name,
            q.symbols,
            q.years,
            logical or tool_call_id.get() or uuid4().hex,
            q.metrics,
        )
        errors = {
            "timeout": ("upstream_timeout", "请求超时"),
            "range_limit": ("invalid_argument", "最多三个年度"),
            "batch_limit": ("invalid_argument", "最多三个标的"),
            "unavailable": ("upstream_unavailable", "工具暂时不可用"),
        }
        if isinstance(effect, str) and effect in errors:
            raise DomainError(*errors[effect], retryable=effect == "timeout")
        rows = []
        for s in q.symbols:
            if effect == "empty" or isinstance(effect, list) and s in effect:
                continue
            for y in q.years:
                data = self.data[s][y]
                if (
                    name == SELECT
                    and data["revenue"] <= 1.1 * self.data[s][y - 1]["revenue"]
                ):
                    continue
                row = dict(symbol=s, year=y)
                if name in SEARCH:
                    row.update(
                        title=f"{NAMES[s]}{y}年"
                        + dict(zip(SEARCH, ["新闻", "公告", "研报"]))[name],
                        source="synthetic",
                        summary="P0 离线合成材料",
                    )
                else:
                    row.update({k: data[k] for k in q.metrics})
                    if effect == "missing_field":
                        row["cashflow"] = None
                rows.append(row)
        limit = int(params.get("limit", params.get("size", "10")))
        start = (int(params.get("page", "1")) - 1) * limit
        return {
            "data" if name in SEARCH else "datas": deepcopy(
                rows[start : start + limit]
            ),
            "_attribution": "synthetic-p0",
            "synthetic": True,
            **(
                {"units": {key: UNITS[key].copy() for key in q.metrics}}
                if name not in SEARCH
                else {}
            ),
        }
