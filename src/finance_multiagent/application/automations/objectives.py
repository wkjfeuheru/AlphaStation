"""Host requirements fixed before execution and scheduled-only answer declarations."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from finance_multiagent.application.delivery.results.service import delivery_requirements
from finance_multiagent.application.sources.measurements import dates, METRICS, TICKER

INSTRUCTIONS = """
本回合是自动执行的任务。按原始说明逐项执行，最后用结构化结果返回自然语言 answer 及 objectives。
每项目标的 requirement 摘录原文，evidence 指明所需凭据，evidence_refs 只能引用实际获得的编号。
纯知识问答可用 answer。查数据、计算、交付文件需要实际结果。不能用工具发现、命令退出或执行意向代替结果。
金融查询或编排可调用 plan_create 提交当前请求。提交后仍在执行的研究用 delegated，交由宿主核验。
部分完成填 partial，无法完成填 unavailable，说明原因。不要在 answer 中显示结构化协议。
"""


class Objective(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    requirement: str = Field(min_length=1, max_length=10000)
    evidence: Literal["answer", "data", "calculation", "file", "plan", "ptc"]
    fulfilled: bool
    evidence_refs: list[str] = Field(default_factory=list, max_length=64)
    reason: str | None = Field(None, max_length=300)


class ScheduledAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    answer: str = Field(min_length=1, max_length=32000)
    completion: Literal["complete", "partial", "unavailable", "delegated"]
    objectives: list[Objective] = Field(min_length=1, max_length=32)


def objectives(text):
    """Lower bounds. Model/route declarations can add obligations, never remove them."""
    needs = set()
    formats = delivery_requirements(text, {})["formats"]
    symbols = sorted(set(TICKER.findall(text)))
    metrics = [name for name in METRICS if name in text or name == "营业收入" and "营收" in text]
    if re.search(r"\bROE\b", text, re.I) and "净资产收益率" not in metrics:
        metrics.append("净资产收益率")
    if "扣非归母净利润" in metrics:
        metrics = [m for m in metrics if m not in {"归母净利润", "净利润"}]
    elif "归母净利润" in metrics:
        metrics = [m for m in metrics if m != "净利润"]
    if re.search(r"[Kk]线", text) and not any(m in metrics for m in ("开盘价","最高价","最低价","收盘价")):
        metrics.extend(["开盘价","最高价","最低价","收盘价"])
    if "收盘价" in metrics and "股价" in metrics:
        metrics.remove("股价")
    from finance_multiagent.application.research.contracts.model import TIME_PATTERNS
    from finance_multiagent.application.research.routing import cache_allowed
    latest = not cache_allowed(text) and any(re.search(p, text, re.I) for p in TIME_PATTERNS.values())
    explain = re.search(r"是什么|什么是|解释|介绍|如何|怎么算|怎么计算|计算方法|概念|原理|公式", text)
    lookup = re.search(r"查询|查找|查一下|查(?=\d)|获取|取数|搜索|检索|拉取|下载|query_\w+|fetch|look up", text, re.I)
    if lookup or (metrics or symbols or re.search(r"行情|财报|新闻|净利|股息率|市盈率", text)) and (
            not explain or latest or symbols):
        needs.add("data")
    if re.search(r"计算|相差|差值|求和|增长率|算出|算一下|calculate|compute", text, re.I) and not (
            explain and not lookup and not symbols):
        needs.add("calculation")
    if re.search(r"(?<![a-z])PTC(?![a-z])|execute_code", text, re.I) and not re.search(
            r"(?:不用|无需|禁止|不要|不使用)\s*(?:PTC|execute_code)", text, re.I) and (not explain or lookup):
        needs.add("ptc")
    names = re.sub(r"(?:创建|生成|写入|保存为|命名为|名为|交付|输出|导出)(?:文件)?", " ", text)
    files = re.findall(r"[\w.-]+\.(?:txt|md|json|csv|docx|pdf|xlsx|png|html|py)(?![a-z0-9])", names, re.I)
    if formats or re.search(r"(?:生成|写入|保存|创建|导出|输出|交付|write|save).{0,40}(?:文件|文档|\.(?:txt|md|json|csv|docx|pdf|xlsx|png|html|py))", text, re.I):
        needs.add("file")
    adjustments = [tag for tag in ("不复权","前复权","后复权") if tag in text]
    return dict(required=sorted(needs), symbols=symbols, metrics=metrics, periods=sorted(dates(text)),
                **({"adjustments": adjustments} if adjustments else {}),
                latest=latest, formats=sorted(formats), files=files if "file" in needs else [])
