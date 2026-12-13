"""Literal, source-bound requirements and deterministic contract revisions."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from datetime import date
import re
import json
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Requirement(Strict):
    field: str = Field(min_length=1, max_length=100)
    kind: Literal["number", "date", "text", "identifier", "count"]
    operator: Literal["eq", "ne", "gt", "gte", "lt", "lte", "between", "in", "not_in"]
    values: list[str] = Field(min_length=1, max_length=32)
    unit: str | None = Field(default=None, max_length=40)
    currency: str | None = Field(default=None, max_length=16)
    period: str | None = Field(default=None, max_length=120)
    subject: str | None = Field(default=None, max_length=120)
    scope: Literal["each_subject", "result"] = "each_subject"


class Operation(Strict):
    action: Literal["add", "replace", "remove"]
    target_id: str | None = None
    source_id: str
    quote: str = Field(min_length=1, max_length=2000)
    constraint: Requirement | None = None


class SourceSpan(Strict):
    source_id: str = Field(min_length=1, max_length=160)
    quote: str = Field(min_length=1, max_length=2000)


class TimeRequirement(SourceSpan):
    kind: Literal["latest_available", "last_closed_session"]


class Clarification(SourceSpan):
    kind: Literal["unknown_unit", "unclear_subject", "ambiguous_date", "conflicting_bounds", "unclear_filter"]
    question: str = Field(min_length=2, max_length=300)


TIME_PATTERNS = {
    "latest_available": r"最新|实时|当前行情|latest",
    "last_closed_session": r"(?:最近|最新|上)(?:的)?(?:一|1)?个?交易日",
}


class Extraction(Strict):
    narrative_summary: str = Field(max_length=4000)
    operations: list[Operation] = Field(default_factory=list, max_length=64)
    notes: list[str] = Field(default_factory=list, max_length=16)
    time_requirements: list[TimeRequirement] = Field(default_factory=list, max_length=16)
    clarifications: list[Clarification] = Field(default_factory=list, max_length=16)


def normalized(value):
    return unicodedata.normalize("NFKC", str(value)).replace("−", "-")


def number(value):
    text = normalized(value).strip()
    require(bool(re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", text)),
            "constraint_clarification", "数值格式需要澄清")
    try:
        result = Decimal(text.replace(",", ""))
    except InvalidOperation as exc:
        raise DomainError("constraint_clarification", "数值格式需要澄清") from exc
    require(result.is_finite(), "constraint_clarification", "数值必须有限")
    return result


def empty_contract():
    return {"schema_version": 1, "revision": 0, "hash": digest([]), "status": "pending",
            "narrative_summary": "", "exact_constraints": [], "ambiguities": [], "processed_sources": []}


def date_value(value):
    text = normalized(value).strip()
    text = re.sub(r"^(\d{4})年(\d{1,2})月(\d{1,2})日$", r"\1-\2-\3", text)
    if not re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", text):
        raise ValueError("日期需要明确的年月日")
    return date(*(int(part) for part in text.split("-")))


COMPARISONS = {
    "gte": r"不低于|不少于|至少|>=|≥|at least",
    "lte": r"不高于|不超过|最多|<=|≤|at most",
    "gt": r"(?<!不)高于|(?<!不)超过|(?<!不)大于|(?<![<>=])>(?!=)|greater than",
    "lt": r"(?<!不)低于|(?<!不)少于|(?<!不)小于|(?<![<>=])<(?!=)|less than",
    "ne": r"不等于|不是|不得为|!=|≠|not equal",
    "not_in": r"排除|不含|不包括|不包含|不得|exclude|not in",
    "between": r"至|到|之间|~|～|between|—|–",
}


def validate_literal(item, quote, *, structured=False):
    text = normalized(quote)
    if structured:
        try:
            raw = json.loads(quote)
            records = raw.get("exact_constraints", []) if isinstance(raw, dict) else []
            require(any(Requirement.model_validate(record) == item for record in records),
                    "constraint_clarification", "结构化条件与用户提交值不一致")
        except (ValueError, TypeError) as exc:
            raise DomainError("constraint_clarification", "请提供有效的结构化条件列表") from exc
    if re.search(r"代码|编号|编码|\bID\b", item.field, re.I):
        require(item.kind == "identifier", "constraint_clarification", "代码和唯一标识必须按原始字符串保留")
    implicit_fields = {"数量": r"\d+\s*(?:只|个|家|项|份)", "证券代码": r"(?<!\d)\d{6}(?!\d)",
                       "市场": r"A股|港股|美股", "截止日期": r"截至|截止"}
    require(item.field in text or bool(re.search(implicit_fields.get(item.field, r"(?!)"), text)),
            "constraint_clarification", "约束指标缺少原文依据")
    for value in [*item.values, item.unit, item.currency, item.period, item.subject]:
        if value is not None:
            literal = normalized(value)
            require(bool(literal) and len(literal) <= 200 and literal in text,
                    "constraint_clarification", "约束字段或取值缺少原文依据")
    if not structured and item.operator in COMPARISONS:
        require(bool(re.search(COMPARISONS[item.operator], text, re.I)),
                "constraint_clarification", "比较方向需要澄清")
    elif not structured and item.operator in {"eq", "in"}:
        require(not any(re.search(pattern, text, re.I) for pattern in COMPARISONS.values()),
                "constraint_clarification", "不能把范围或排除条件改为相等条件")
    expected = 2 if item.operator == "between" else None if item.operator in {"in", "not_in"} else 1
    require(expected is None or len(item.values) == expected, "constraint_clarification", "比较值数量不符")
    if item.kind == "number" and re.search(r"利润|收入|营收|市值|股价|规模|金额|费率|增长率", item.field):
        require(item.unit or item.currency, "constraint_clarification", "请明确筛选阈值的单位")
    if item.kind in {"number", "count"}:
        for value in item.values:
            number(value)
            require(bool(re.search(r"(?<![\d.])" + re.escape(normalized(value)) + r"(?![\d.])", text)),
                    "constraint_clarification", "数值不是原文中的完整数值")
        if item.operator == "between":
            require(number(item.values[0]) <= number(item.values[1]), "constraint_clarification", "区间顺序需要澄清")
    if item.kind in {"text", "identifier"}:
        require(item.operator in {"eq", "ne", "in", "not_in"}, "constraint_clarification", "文本条件不可作数值比较")
    if item.kind == "count":
        require(item.scope == "result" and all(number(v) >= 0 and number(v) == int(number(v)) for v in item.values),
                "constraint_clarification", "数量须为非负整数且用于结果整体")
    if item.kind == "date":
        try:
            dates = [date_value(v) for v in item.values]
            require(item.operator != "between" or dates[0] <= dates[1], "constraint_clarification", "日期区间反向")
        except ValueError as exc:
            raise DomainError("constraint_clarification", "请明确有效的年月日，不能猜测相对日期") from exc


def validate_bounds(items):
    from finance_multiagent.application.research.contracts.validation import SCALES
    groups = {}
    for item in items:
        if item["kind"] not in {"number", "count", "date"} or item["operator"] not in {"eq", "gt", "gte", "lt", "lte", "between"}:
            continue
        unit = normalized(item.get("unit") or "")
        family, factor = SCALES.get(unit, (unit, Decimal(1)))
        values = ([date_value(v) for v in item["values"]] if item["kind"] == "date"
                  else [number(v) * factor for v in item["values"]])
        key = tuple(item.get(k) for k in ("field", "subject", "scope", "period", "currency", "kind")) + (family,)
        lower, upper = groups.get(key, (None, None))
        op = item["operator"]
        if op in {"eq", "gte", "gt", "between"}:
            bound = (values[0], op == "gt")
            lower = max(lower, bound) if lower else bound
        if op in {"eq", "lte", "lt", "between"}:
            bound = (values[-1], op != "lt")
            upper = min(upper, bound) if upper else bound
        require(not lower or not upper or lower[0] < upper[0] or
                (lower[0] == upper[0] and not lower[1] and upper[1]),
                "constraint_clarification", "条件区间冲突，请明确更正")
        groups[key] = lower, upper


def fingerprint(contract):
    # Preserve all v1 hashes until an actual requirement changes.
    times = contract.get("time_requirements")
    items = contract["exact_constraints"]
    return digest({"exact_constraints": items, "time_requirements": times} if times else items)


def parse_proposal(raw):
    if isinstance(raw, dict) and "ambiguities" in raw:
        # v1 proposals cannot distinguish notes from questions. Never silently discard them.
        raw = dict(raw)
        questions = raw.pop("ambiguities")
        require(questions == [], "constraint_clarification", "研究条件需要澄清", {"questions": questions})
    return Extraction.model_validate(raw)


def merge(current, proposal, sources):
    proposal = parse_proposal(proposal)
    questions = []
    for span in [*proposal.clarifications, *proposal.time_requirements]:
        if span.quote not in sources.get(span.source_id, ""):
            raise ValueError("缺少连续原文引用")
        if isinstance(span, TimeRequirement):
            if not re.search(TIME_PATTERNS[span.kind], span.quote, re.I):
                raise ValueError("动态时间缺少原文依据")
            continue
        if span.kind in {"unknown_unit", "unclear_filter"}:
            clause = re.sub(r"(?:无需|无须|不用|不需要|不设|未指定)(?:筛选|阈值|限制|条件)+", "", span.quote)
            if not re.search(r"筛选|门槛|阈值|[<>≤≥]|以上|以下|超[过出]|高于|低于|不少于|至少|最多|大于|小于|介于|等于|限制|排名|前\d+", clause):
                continue
        if span.kind == "ambiguous_date":
            temporal = "|".join(TIME_PATTERNS.values())
            if re.search(temporal, span.quote, re.I) and not re.search(
                    r"或|还是|今年|明年|去年|上月|下月|同期|季度|\d{4}年", span.quote):
                continue
        questions.append(span.question)
    require(not questions, "constraint_clarification", "研究条件需要澄清", {"questions": questions})
    result = deepcopy(current)
    items = {row["id"]: row for row in result["exact_constraints"]}
    for op in proposal.operations:
        require(op.source_id in sources and op.quote in sources[op.source_id],
                "constraint_clarification", "约束引用与用户原文不一致")
        old = items.get(op.target_id)
        if op.action != "add":
            require(old is not None, "constraint_clarification", "要修改的条件已变化")
            require(old["field"] in op.quote or "全部" in op.quote,
                    "constraint_clarification", "未明确指出要修改的条件")
            pattern = r"取消|撤销|删除|不再|remove|drop" if op.action == "remove" else r"改为|修改|调整|替换|改成|change|replace"
            require(bool(re.search(pattern, op.quote, re.I)) or
                    (op.action == "replace" and op.source_id == "structured_request"),
                    "constraint_clarification", "修改或撤销需要明确指令")
        if op.action == "remove":
            require(op.constraint is None, "constraint_clarification", "撤销操作不能新增条件")
            del items[op.target_id]
            continue
        require(op.constraint is not None, "constraint_clarification", "缺少条件内容")
        validate_literal(op.constraint, op.quote, structured=op.source_id == "structured_request")
        data = op.constraint.model_dump()
        if op.action == "add":
            duplicates = [row for row in items.values() if all(row.get(k) == data[k]
                          for k in ("field", "subject", "scope", "operator"))]
            if duplicates:
                require(all(all(row.get(k) == v for k, v in data.items()) for row in duplicates),
                        "constraint_clarification", "新条件与已有条件冲突，请明确替换")
                continue
            key = "rc_" + digest({"source": op.source_id, "quote": op.quote, "value": data})[7:31]
        else:
            key = op.target_id
        normalized_values = ([format(number(v), "f") for v in data["values"]] if data["kind"] in {"number", "count"}
                             else [date_value(v).isoformat() for v in data["values"]] if data["kind"] == "date"
                             else list(data["values"]))
        items[key] = {"id": key, **data, "normalized_values": normalized_values,
                      "source_id": op.source_id, "quote": op.quote}
    validate_bounds(items.values())
    result["exact_constraints"] = list(items.values())
    times = list(current.get("time_requirements", []))
    for key, text in sources.items():
        if key.startswith("supplement:"):
            if (re.search(r"(?:改为|改成|调整为|指定|明确|以).{0,12}(?:交易日|最新|实时|\d{4}[-年/]\d{1,2}[-月/]\d{1,2})", text)
                    or re.fullmatch(r"\s*\d{4}[-年/]\d{1,2}[-月/]\d{1,2}日?\s*", text)):
                times.clear()
            elif re.search(r"取消.{0,6}(?:交易日|最新|实时)", text):
                times.clear()
                continue
        for span in proposal.time_requirements:
            if span.source_id == key and span.model_dump() not in times:
                times.append(span.model_dump())
        if not any(t["source_id"] == key for t in times) and not re.search(r"无须最新|无需最新|不需要最新|不要最新", text):
            for kind in ("last_closed_session", "latest_available"):
                match = re.search(TIME_PATTERNS[kind], text, re.I)
                if match and re.search(r"股价|报价|行情|收盘|价格|交易日|净利润|营收|财报|数据|实时", text):
                    times.append({"source_id": key, "kind": kind, "quote": match[0]})
                    break
    result.update(time_requirements=times, notes=proposal.notes, schema_version=2)
    value_hash = fingerprint(result)
    result.update(hash=value_hash, revision=current["revision"] + int(value_hash != current["hash"]),
                  narrative_summary=proposal.narrative_summary, status="ready", ambiguities=[])
    return result
