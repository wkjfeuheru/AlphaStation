"""Extract bounded, source-addressable financial observations from a recorded MCP response."""

from datetime import date, datetime, timezone
from decimal import Decimal
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import SHANGHAI

# fuyao uses these documented field units for its A-share price snapshot.
SNAPSHOT_UNITS = {
    "last_price": "元",
    "open_price": "元",
    "high_price": "元",
    "low_price": "元",
    "prev_price": "元",
    "price_change": "元",
    "price_change_ratio_pct": "%",
    "turnover": "元",
}


INCOME_SCHEMA = (
    "https://github.com/Hithink-Tech-Org/Financial-API/blob/"
    "ebd2c40b5b676af3c268b3742e00c5899cdc9520/skills/hithink-finance-mcp/references/mcp/a-share/financials.md#L443-L461"
)

INCOME_METRICS = {
    "net_profit",
    "parent_holder_net_profit",
    "operating_income",
    "operating_costs",
    "operating_profit",
    "profit_total",
    "income_tax_expense",
    "research_and_development_expenses",
    "sales_fee",
    "manage_fee",
}


def evidence_record(row, ticker, as_of, *, raw_result=None):
    result = {
        "request_id": row.request_id,
        "result_hash": row.result_hash,
        "source": row.source,
        "tool": row.tool,
        "as_of": row.as_of.isoformat() if row.as_of else None,
        "locator": row.locator,
        "snippet": row.snippet,
        "pit_quality": row.pit_quality,
    }
    facts = []
    data = row.raw_result if raw_result is None else raw_result
    payload = data.get("data") or {} if isinstance(data, dict) else {}
    cutoff = date.fromisoformat(as_of)
    if row.tool in {
        "fuyao::get_a_share_prices_snapshot",
        "fuyao::get_a_share_financials_income_statements",
    } and isinstance(payload, dict):
        for i, item in enumerate(payload.get("item", [])):
            if str(item.get("ticker", "")).upper() != ticker.upper().split(".")[0]:
                continue
            snapshot = row.tool.endswith("prices_snapshot")
            millis = payload.get("timestamp") if snapshot else item.get("report_date_ms")
            if not isinstance(millis, (int, float)):
                continue
            published = datetime.fromtimestamp(millis / 1000, timezone.utc).astimezone(SHANGHAI).date()
            if published > cutoff:
                continue
            units = SNAPSHOT_UNITS if snapshot else {k: "元" for k in INCOME_METRICS}
            if not snapshot:
                if item.get("currency") != "CNY":
                    continue
                units["basic_eps"] = "元/股"
            for key, unit in sorted(units.items()):
                number = item.get(key)
                if type(number) in (float, int) and Decimal(str(number)).is_finite():
                    facts.append(
                        {
                            "fact_id": f"{key}_{row.id.hex[-8:]}_{i}",
                            "metric": key,
                            "value": str(number),
                            "unit": unit,
                            "request_id": row.request_id,
                            "as_of": published.isoformat(),
                            "period_end_ms": item.get("period_end_ms"),
                            "period": item.get("fiscal_period"),
                            "currency": "CNY",
                            "path": f"/data/item/{i}/{key}",
                            "ticker": ticker,
                        }
                    )
    return facts, result


def derived_fact(name, op, left, right):
    require(left["unit"] == right["unit"], "invalid_argument", "两个输入事实必须同单位")
    a, b = Decimal(str(left["value"])), Decimal(str(right["value"]))
    require(op == "difference" or (op == "ratio" and b != 0), "invalid_argument", "公式无效或分母为零")
    value = a - b if op == "difference" else a / b
    return {
        "fact_id": name,
        "metric": name,
        "value": str(value),
        "unit": left["unit"] if op == "difference" else "倍",
        "request_id": left["request_id"],
        "input_fact_ids": [left["fact_id"], right["fact_id"]],
        "operation": op,
    }


METRICS = {
    "last_price": "最新成交价",
    "open_price": "开盘价",
    "high_price": "最高价",
    "low_price": "最低价",
    "prev_price": "前收盘价",
    "price_change": "涨跌额",
    "price_change_ratio_pct": "涨跌幅",
    "turnover": "成交额",
    "operating_income": "营业收入",
    "operating_costs": "营业成本",
    "operating_profit": "营业利润",
    "net_profit": "净利润",
    "parent_holder_net_profit": "归母净利润",
    "income_tax_expense": "所得税费用",
    "sales_fee": "销售费用",
    "research_and_development_expenses": "研发费用",
    "interest_expenses": "利息费用",
    "profit_total": "利润总额",
    "manage_fee": "管理费用",
    "basic_eps": "基本每股收益",
    "gross_margin_pct": "毛利率",
    "operating_margin_pct": "营业利润率",
    "net_margin_pct": "净利率",
    "parent_profit_share_pct": "归母净利润占净利润比例",
    "static_pe": "静态市盈率",
}
FORMULAS = {
    "operating_margin_pct": ("operating_profit", "operating_income"),
    "net_margin_pct": ("net_profit", "operating_income"),
    "parent_profit_share_pct": ("parent_holder_net_profit", "net_profit"),
    "gross_margin_pct": ("operating_costs", "operating_income"),
}


def statement_ratios(facts):
    periods = [f["period_end_ms"] for f in facts if f.get("period_end_ms")]
    if not periods:
        return []
    index = {f["metric"]: f for f in facts if f.get("period_end_ms") == max(periods)}
    result = []
    for metric, (numerator, denominator) in FORMULAS.items():
        left, right = index.get(numerator), index.get(denominator)
        if not left or not right or left["request_id"] != right["request_id"] or left["unit"] != right["unit"]:
            continue
        a, b = Decimal(left["value"]), Decimal(right["value"])
        if b <= 0:
            continue
        value = (1 - a / b if metric == "gross_margin_pct" else a / b) * 100
        result.append(
            {
                "fact_id": metric,
                "metric": metric,
                "value": str(value.quantize(Decimal(".0001"))),
                "unit": "%",
                "request_id": left["request_id"],
                "input_fact_ids": [left["fact_id"], right["fact_id"]],
                "operation": metric,
                "ticker": left["ticker"],
                "as_of": left["as_of"],
            }
        )
    return result


def annual_multiple(facts):
    """Static P/E from the latest disclosed full-year EPS. Never relabel annual EPS as TTM."""
    model = {
        "method": "static_pe",
        "assumptions": ["最新可核验快照与同一标的已披露年度每股收益；非滚动市盈率。"],
        "limitations": ["未取得贴现参数或同口径可比公司时，不能推导目标价格。"],
        "fact_ids": [],
    }
    prices = sorted(
        (f for f in facts if f.get("metric") == "last_price" and f.get("unit") == "元"),
        key=lambda f: f["as_of"],
        reverse=True,
    )
    if not prices:
        return [], model
    price = prices[0]
    eps = sorted(
        (
            f
            for f in facts
            if f.get("metric") == "basic_eps"
            and f.get("period") == "FY"
            and f.get("unit") == "元/股"
            and f.get("as_of") <= price["as_of"]
            and f["ticker"] == price["ticker"]
            and f["currency"] == price["currency"]
        ),
        key=lambda f: f.get("period_end_ms") or 0,
        reverse=True,
    )
    if not eps or Decimal(price["value"]) <= 0 or Decimal(eps[0]["value"]) <= 0:
        return [], model
    earnings = eps[0]
    pe = {
        "fact_id": "static_pe",
        "value": str(
            (Decimal(price["value"]) / Decimal(earnings["value"])).quantize(Decimal(".0001")).normalize()
        ),
        "unit": "倍",
        "metric": "static_pe",
        "as_of": price["as_of"],
        "ticker": price["ticker"],
        "request_id": price["request_id"],
        "input_fact_ids": [price["fact_id"], earnings["fact_id"]],
        "operation": "ratio",
    }
    model.update(fact_ids=[pe["fact_id"]], input_fact_ids=pe["input_fact_ids"], as_of=price["as_of"])
    return [pe], model


METHOD_NOTES = {
    "net_profit": "净利润为合并净利润，包含归属于母公司股东和少数股东的损益。",
    "parent_holder_net_profit": "归母净利润指归属于母公司股东的净利润，不代表实际分红。",
    "operating_margin_pct": "营业利润率为营业利润除以营业收入。",
    "gross_margin_pct": "毛利率为营业收入减营业成本后的差额除以营业收入。",
    "net_margin_pct": "净利率为合并净利润除以营业收入。",
    "parent_profit_share_pct": "归母净利润占比为归母净利润除以合并净利润。",
    "static_pe": "静态市盈率为行情快照的最新成交价除以最近已披露年度合并利润表中的基本每股收益。每股收益直接取披露值，未作非经常性损益调整。缺少可比公司与贴现参数，不能推导目标价或同业排名。",
    "dcf_equity_value": "股权价值来自冻结技能包 DCF 脚本，输入须为计划中的显式假设。",
    "dcf_per_share_value": "每股价值来自冻结技能包 DCF 脚本，不是静态市盈率。",
    "comps": "可比估值来自冻结技能包 comparison 脚本及计划中的同口径名单。",
}


def method_notes(facts, claims):
    used = {key for claim in claims for key in claim["fact_ids"]}
    metrics = {f["metric"] for f in facts if f["fact_id"] in used}
    return "\n".join(
        [
            "金额以来源标示的币种和单位列示，价格保留来源精度，末尾零不影响数值。",
            *(note for metric, note in METHOD_NOTES.items() if metric in metrics),
        ]
    )


def reporting_dates(facts):
    dates = set()
    for fact in facts:
        if fact.get("period_end_ms"):
            end = datetime.fromtimestamp(fact["period_end_ms"] / 1000, SHANGHAI).date()
            dates.add(f"财报期末 {end}，披露日 {fact['as_of']}")
        elif fact["metric"] == "last_price":
            dates.add("行情快照日 " + fact["as_of"])
    return "；".join(sorted(dates))


def format_context(text, inputs, facts):
    """Use semantic labels for verified identifiers; financial figures still require fact tokens."""
    import re

    ticker = inputs["ticker"]
    period_days = sorted(
        {
            datetime.fromtimestamp(f["period_end_ms"] / 1000, timezone.utc).astimezone(SHANGHAI).date()
            for f in facts
            if f.get("period_end_ms")
        }
    )
    market_days = sorted(
        {date.fromisoformat(f["as_of"][:10]) for f in facts if f.get("metric") == "last_price"}
    )

    def label(fragment):
        fragment = re.sub(
            r"(?<![\w.])" + re.escape(ticker) + r"(?![\w.])", "研究标的", fragment, flags=re.ASCII | re.I
        )
        days = {date.fromisoformat(inputs["as_of"]): "研究日"}
        for f in facts:
            if f.get("as_of"):
                days[date.fromisoformat(f["as_of"][:10])] = (
                    "行情快照日" if f.get("metric") == "last_price" else "数据披露日"
                )
        for day in period_days:
            days[day] = "财报期末"
        for day, replacement in days.items():
            for literal in (day.isoformat(), f"{day.year}年{day.month}月{day.day}日"):
                fragment = fragment.replace(literal, replacement)
        if period_days:
            year = period_days[-1].year
            for y, name in ((year, "本报告年度"), (year - 1, "上年同期")):
                fragment = re.sub(r"FY\s*" + str(y) + r"(?!\d)", name, fragment, flags=re.I)
            if market_days:
                months = (market_days[-1].year - year) * 12 + market_days[-1].month - period_days[-1].month
                if months > 1:
                    fragment = re.sub(
                        r"(间隔|相距|相隔)(?:近|约)?" + str(months) + r"\s*个月", r"\1多个自然月", fragment
                    )
        return re.sub(r"(?m)(^|[；;])\s*\d{1,2}[.)、]\s+", r"\1\n- ", fragment)

    return "".join(
        part if part.startswith("{{fact:") else label(part)
        for part in re.split(r"(\{\{fact:[A-Za-z0-9_.-]+\}\})", text)
    )


def instructions(task_key):
    from finance_multiagent.application.delivery.reports.reports import SECTIONS
    from finance_multiagent.application.delivery.reports.reports import GAP

    return {
        "fetch": "请分别获取标的 A 股价格快照（get_a_share_prices_snapshot）与最近可得合并利润表（get_a_share_financials_income_statements，一期即可）。研究时点限制必须说明。辅助披露资料按需查询。facts 和 evidence 由系统从已记录调用生成，最终这两个端口返回空数组。",
        "fin_analyze": "用已验证事实进行财务分析。可调用 evidence_record 计算差额或比值，缺少报表则明确说明限制。输出 analysis 为中文，facts 返回空数组，系统绑定计算结果。",
        "valuation": "使用冻结的资料和技能，在证据足够时建模估值。model_artifact 必须给出方法、假设和 fact_ids，数字通过 evidence_record 记录。输入不足则说明缺口，不给目标价。",
        "draft": "输出 report 字符串（Markdown）。只用以下七个二级标题，每行格式为 ## 标题，标题依次为："
        + "、".join(SECTIONS)
        + "。每章给出与标的有关的正文，缺证据处明确说明。所有阿拉伯数字（包括代码、日期、章号）禁止手写，数值仅用 {{fact:实际fact_id}}，单位由系统填充。至少引用一个上游事实。没有冻结模型时估值章正文必须逐字为："
        + GAP
        + " 仅在模型事实充足时引用其模型结论。正文末尾说明数据口径、时点和免责声明。",
        "review": "独立复核冻结版报告的事实、逻辑、模型。输出 verdict 对象，status 为 pass、pass_with_notes 或 request_revision，findings 为数组；每条含 finding_id、aspect、severity、reason、suggested_action 和定位。",
    }.get(task_key, "根据绑定输入执行当前研究，区分可验证事实与资料缺口。")
