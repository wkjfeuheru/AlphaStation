"""Request-only finance vocabulary for discovery. Never grants access to a tool."""

import re

# Longer expressions win when several terms start at the same position.
_TERMS = {
    "query_finance_data": (
        "财务数据",
        "财务指标",
        "营业收入",
        "营业总收入",
        "营收",
        "归母净利润",
        "净利润",
        "扣非净利润",
        "扣非归母净利润",
        "总资产",
        "资产总计",
        "资产合计",
        "总负债",
        "负债合计",
        "负债总额",
        "资产负债率",
        "净资产收益率",
        "经营现金流",
        "现金流量净额",
        "revenue",
        "net profit",
        "roe",
        "total assets",
        "total liabilities",
    ),
    "query_market_data": (
        "实时行情",
        "行情数据",
        "股价",
        "收盘价",
        "开盘价",
        "最新价",
        "涨跌幅",
        "成交量",
        "换手率",
        "closing price",
        "stock price",
    ),
    "search_announcements": (
        "公告",
        "公司公告",
        "公告检索",
        "announcement",
        "announcements",
    ),
    "search_reports": ("研报", "研究报告", "券商报告", "research report"),
    "search_news": ("新闻", "资讯", "快讯", "news"),
    "query_macro_data": (
        "宏观数据",
        "居民消费价格",
        "国内生产总值",
        "gdp",
        "cpi",
        "ppi",
    ),
    "query_industry_data": ("行业估值", "行业排名", "板块排名", "行业数据"),
    "select_astock": ("选股", "筛选股票", "筛选a股", "a股筛选"),
}
_OWNER = {term: name for name, terms in _TERMS.items() for term in terms}
_SEGMENTS = re.compile(
    "|".join(
        (r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])")
        if term.isascii()
        else re.escape(term)
        for term in sorted(_OWNER, key=len, reverse=True)
    )
)
_NO_LOOKUP = re.compile(
    r"定义|什么是|是什么|含义|解释|区别|怎么算|如何计算|暂不|无需|不要|禁止|不(?:必|用|允许)?(?:查询|检索|联网|取数)"
)
_REQUEST = re.compile(
    r"查|检索|找出|列出|给出|获取|对比|比较|筛选|最新|实时|近[一二三四五六七八九十\d]+[年月日]|20\d{2}年?"
)
_FREQUENT = {"query_finance_data", "query_market_data", "search_announcements"}


def search_hints(query):
    """Map segmented phrases to the names used in the live and frozen catalogs."""
    weights = {}
    for term in dict.fromkeys(_SEGMENTS.findall(query.casefold())):
        name = _OWNER[term]
        for key in (name, "iwencai__" + name):
            weights[key] = weights.get(key, 0) + 1
    return weights


def preferred_tools(text, available):
    """Use up to two relevant, unambiguous tools already visible to this role."""
    if (
        not isinstance(text, str)
        or _NO_LOOKUP.search(text)
        or not _REQUEST.search(text)
    ):
        return ()
    hints = search_hints(text)
    selected = []
    for name in sorted(_FREQUENT, key=lambda n: (-hints.get(n, 0), n)):
        if name not in hints:
            continue
        matches = [key for key in (name, "iwencai__" + name) if key in available]
        if len(matches) == 1:
            selected.append(matches[0])
    return tuple(selected[:2])
