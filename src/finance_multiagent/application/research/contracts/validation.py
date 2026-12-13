"""Host-side evaluation using authorized raw evidence, never a model's verdict."""
from decimal import Decimal
import operator

from pydantic import Field

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.research.contracts.model import Strict
from finance_multiagent.application.research.contracts.model import normalized
from finance_multiagent.application.research.contracts.model import number
from finance_multiagent.application.research.contracts.model import date_value


class Binding(Strict):
    constraint_id: str = Field(max_length=80)
    subject: str = Field(default="", max_length=120)
    evidence_ref: str = Field(max_length=100)
    pointer: str = Field(max_length=500)
    subject_pointer: str | None = Field(default=None, max_length=500)


SCALES = {"元": ("money", Decimal(1)), "万元": ("money", Decimal(10000)),
          "亿元": ("money", Decimal(100000000)), "%": ("ratio", Decimal(".01")),
          "基点": ("ratio", Decimal(".0001")), "bp": ("ratio", Decimal(".0001"))}


def pointer(value, path):
    if not path or not path.startswith("/"):
        raise ValueError("需要精确的证据字段路径")
    for part in path[1:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list):
            if not key.isascii() or not key.isdigit() or str(int(key)) != key:
                raise ValueError("无效的 JSON 数组索引")
            value = value[int(key)]
        else:
            value = value[key]
    return value


def compare(item, actual, actual_unit):
    values = item["values"]
    if item["kind"] in {"number", "count"}:
        actual = number(actual)
        values = [number(v) for v in values]
        unit, actual_unit = normalized(item.get("unit") or ""), normalized(actual_unit or "")
        if unit != actual_unit:
            expected_scale, source_scale = SCALES.get(unit), SCALES.get(actual_unit)
            if not expected_scale or not source_scale or expected_scale[0] != source_scale[0]:
                raise ValueError("证据单位缺失或无法转换")
            actual *= source_scale[1] / expected_scale[1]
    elif item["kind"] == "date":
        actual, values = date_value(actual), [date_value(v) for v in values]
    else:
        if not isinstance(actual, str):
            raise ValueError("标识与文本必须有原始字符串值")
        if item["kind"] != "identifier":
            actual, values = normalized(actual), [normalized(v) for v in values]
    op = item["operator"]
    if op in {"in", "not_in"}:
        return (actual in values) == (op == "in")
    if op == "between":
        return values[0] <= actual <= values[1]
    return {"eq": operator.eq, "ne": operator.ne, "gt": operator.gt, "gte": operator.ge,
            "lt": operator.lt, "lte": operator.le}[op](actual, values[0])


def bound_subject(source, binding):
    parent = binding["pointer"].rpartition("/")[0]
    subject_path = binding.get("subject_pointer")
    if subject_path:
        if subject_path.rpartition("/")[0] != parent:
            raise ValueError("标的与数值必须来自同一条证据记录")
        return pointer(source["value"], subject_path)
    if parent:
        raise ValueError("嵌套证据必须明确同一记录的标的路径")
    return source.get("subject")


def evaluate(contract, body, sources):
    items = contract.get("exact_constraints", [])
    if contract.get("status") != "ready":
        return [{"constraint_id": "contract", "status": "unverified", "reason": "研究条件尚未准备完成"}]
    if not items:
        return []
    if body.get("constraint_revision") != contract["revision"] or body.get("constraint_hash") != contract["hash"]:
        return [{"constraint_id": row["id"], "status": "unverified", "reason": "结果未按当前约束版本复核"} for row in items]
    subjects = set(body.get("constraint_subjects", []))
    subjects.update(c["subject"] for c in body.get("claims", []) if c.get("subject"))
    checks = []
    for item in items:
        if item["kind"] == "count":
            bindings = [b for b in body.get("constraint_bindings", []) if b["constraint_id"] == item["id"]]
            verified = set()
            for b in bindings:
                try:
                    source = sources[b["evidence_ref"]]
                    value = pointer(source["value"], b["pointer"])
                    actual = bound_subject(source, b)
                    if not source.get("missing") and actual == b.get("subject") == value and actual in subjects:
                        verified.add(actual)
                except (KeyError, TypeError, ValueError, IndexError):
                    continue
            status = "unverified" if not subjects or verified != subjects else (
                "passed" if compare(item, str(len(subjects)), item.get("unit")) else "violated")
            checks.append({"constraint_id": item["id"], "status": status,
                           "reason": "按有证据的结果对象去重计数" if status != "unverified" else "结果对象尚未逐项核验，不能确认数量"})
            continue
        targets = [item["subject"]] if item.get("subject") else sorted(subjects) if item["scope"] == "each_subject" else [""]
        outcomes = []
        for subject in targets or [""]:
            bindings = [b for b in body.get("constraint_bindings", [])
                        if b["constraint_id"] == item["id"] and b.get("subject", "") == subject]
            status, reason = "unverified", "缺少唯一的约束证据对应关系"
            if len(bindings) == 1:
                b = bindings[0]
                try:
                    source = sources[b["evidence_ref"]]
                    if source.get("missing"):
                        raise ValueError("证据缺少必要元数据")
                    value = source["value"]
                    observed_subject = bound_subject(source, b) if subject else None
                    if subject and observed_subject != subject:
                        raise ValueError("证据标的与约束不匹配")
                    field = b["pointer"].rsplit("/", 1)[-1].replace("~1", "/").replace("~0", "~")
                    if field != item["field"]:
                        raise ValueError("证据字段与条件不匹配，不能猜测指标别名")
                    for name in ("period", "currency"):
                        if item.get(name) and item[name] != source.get(name):
                            raise ValueError("证据期间或币种与条件不匹配")
                    passed = compare(item, pointer(value, b["pointer"]), source.get("unit"))
                    status, reason = ("passed", "证据满足条件") if passed else ("violated", "证据不满足条件")
                except (KeyError, TypeError, ValueError, IndexError, DomainError):
                    reason = "证据不足、字段不匹配或取值无法精确比较"
            outcomes.append({"subject": subject, "status": status, "reason": reason})
        status = "violated" if any(o["status"] == "violated" for o in outcomes) else (
            "passed" if all(o["status"] == "passed" for o in outcomes) else "unverified")
        checks.append({"constraint_id": item["id"], "status": status, "reason": "；".join(dict.fromkeys(o["reason"] for o in outcomes)),
                       "subjects": outcomes})
    return checks
