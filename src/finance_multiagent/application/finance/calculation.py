"""Admission, replay and receipt for the compute-only Direct task."""

from decimal import Decimal, DecimalException, localcontext
from pathlib import Path
import re

from finance_multiagent.harness.runtime.launcher import TurnCancelled
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.finance import arithmetic as calculation_kernel
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest

MODE = "pure_calculation"
OPERATIONS = {"add": "求和", "subtract": "首值减次值", "multiply": "乘积", "divide": "首值除以次值",
              "mean": "算术平均", "percent_change": "变动率（末值减首值，再除以首值）"}
DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")


def validate_spec(spec):
    require(isinstance(spec, dict) and set(spec) == {"operation", "values"},
            "validation_failed", "纯计算需要 operation 与有序十进制 values")
    op, values = spec["operation"], spec["values"]
    require(isinstance(op, str) and op in OPERATIONS, "validation_failed", "未知纯计算运算")
    require(isinstance(values, list) and 2 <= len(values) <= 64 and
            (op in {"add", "mean", "multiply"} or len(values) == 2),
            "validation_failed", "请提供运算所需的有序数值")
    require(all(isinstance(v, str) and 0 < len(v) <= 34 and DECIMAL.fullmatch(v) for v in values),
            "validation_failed", "每个操作数须为有限十进制字符串")
    try:
        return calculation_kernel.evaluate(op, values)
    except DecimalException as exc:
        raise DomainError("validation_failed", "计算未定义，请检查分母及输入范围") from exc


# Dates and identifiers must be consumed whole, including their numeric components.
NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+"
CURRENCY = r"人民币|美元|港元|欧元|英镑|日元|USD|CNY|RMB|HKD|EUR|GBP|JPY"
CURRENCY_ALIASES = {"USD": "美元", "CNY": "元", "RMB": "元", "人民币": "元", "HKD": "港元",
                    "EUR": "欧元", "GBP": "英镑", "JPY": "日元"}
QUANTITY = re.compile(
    r"(?P<identifier>\d{4}[-/]\d{1,2}[-/]\d{1,2}|[0-9]+\.[A-Za-z]+|[A-Za-z_]+[0-9]+|"
    r"[0-9]+(?:\.[0-9]+)?[eE][+-]?[0-9]+)|"
    rf"(?<![A-Za-z_0-9.])(?P<literal>(?:(?P<sign>[+＋\-−－负])[ \t]*)?(?:(?P<prefix>{CURRENCY}|[$￥¥€£])[ \t]*)?"
    rf"(?P<number>{NUMBER})(?:[ \t]*(?P<unit>[%％]|(?:万亿|亿|万|千|百)?"
    rf"(?:{CURRENCY}|元|股|份|人|吨|件)|万亿|亿|万|千|百))?)(?![A-Za-z_0-9])"
)
SCALES = {"万亿": 12, "亿": 8, "万": 4, "千": 3, "百": 2}
# Bare literals can end at arithmetic words or punctuation. Unknown adjoining
# unit text is deliberately left for clarification.
FOLLOWING_WORD = re.compile(r"(和|与|及|或|到|至|增|降|变|为|是|求|算|减|加|乘|除|相|比|的|分别|"
                            r"提高|下降|上升|增长|涨|跌|再|后|等于|之间|平均|合计|总计|是多少|吗|呢)")
ENGLISH_OPERATOR = re.compile(r"(?:and|or|to|from|by|plus|minus|times|divided|multiplied|is|equals|over)\b", re.I)


def _message_quantities(message):
    available = {}
    previous_end = None
    for match in QUANTITY.finditer(message):
        if match["identifier"]:
            continue
        raw = match["literal"].strip()
        start, end = match.end() - len(raw), match.end()
        sign = match["sign"]
        if sign in ("+", "＋", "-", "−", "－") and previous_end is not None and (
            start == previous_end or (len(raw) > 1 and raw[1].isspace() and not message[previous_end:start].strip())
        ):
            raw = raw[1:].lstrip()
            start = end - len(raw)
            sign = None
        previous_end = end
        tail = message[end:].lstrip()
        if re.match(r"[%％]|[.][0-9]", tail):
            continue
        if re.match(r"[A-Za-z]", tail) and not ENGLISH_OPERATOR.match(tail):
            continue
        if re.match(r"[\u3400-\u9fff]", tail) and not FOLLOWING_WORD.match(tail):
            continue
        if re.match(r"[/／每]\s*[A-Za-z\u3400-\u9fff]", tail):
            continue
        if message[max(0, start - 16):start].rstrip().endswith(("负", "$", "￥", "¥", "€", "£")):
            continue
        available.setdefault(raw, []).append((match, start, end, sign))

    return available


def _chat_spec(spec, message):
    require(isinstance(spec, dict) and set(spec) == {"operation", "values"} and
            isinstance(spec["values"], list) and 2 <= len(spec["values"]) <= 64 and
            all(isinstance(v, str) and 0 < len(v) <= 100 for v in spec["values"]),
            "validation_failed", "计算器需要运算和从原文摘录的有序操作数")
    available = _message_quantities(message)
    values, units, operands = [], [], []
    for raw in spec["values"]:
        require(available.get(raw), "validation_failed", "操作数须逐字匹配本条用户消息中的完整数值和单位")
        match, start, end, sign = available[raw].pop(0)
        suffix = match["unit"] or ""
        scale = next((s for s in SCALES if suffix.startswith(s)), "")
        unit = suffix[len(scale):].replace("％", "%")
        unit = CURRENCY_ALIASES.get(unit, unit)
        prefix = CURRENCY_ALIASES.get(match["prefix"], match["prefix"])
        require(not prefix or not unit or prefix == unit, "validation_failed", "金额单位不一致")
        unit = prefix or unit
        with localcontext() as ctx:
            ctx.prec = 100
            number = Decimal(match["number"].replace(",", "")).scaleb(SCALES.get(scale, 0))
            if unit == "%":
                number = number.scaleb(-2)
            if sign in ("-", "−", "－", "负"):
                number = -number
            values.append(format(number, "f"))
        units.append(unit if unit != "%" else "")
        operands.append({"text": raw, "start": start, "end": end})

    operation = spec["operation"]
    if operation == "multiply":
        result_unit = "×".join(u for u in units if u)
    elif operation == "divide" and len(units) == 2:
        top, bottom = units
        result_unit = "" if top == bottom else (f"{top or '1'}/{bottom}" if bottom else top)
    else:
        require(len(set(units)) == 1, "validation_failed", "此运算需要口径一致的单位")
        result_unit = "%" if operation == "percent_change" else units[0]
    return {"operation": operation, "values": values}, operands, result_unit


def freeze_inputs(inputs, *, actor, turn=None):
    spec = inputs.get("calculation")
    source = {"kind": "user_plan_input", "actor": actor}
    if turn is not None:
        message = turn.input_json.get("content")
        require(isinstance(message, str), "validation_failed", "缺少原始用户消息")
        spec, operands, unit = _chat_spec(spec, message)
        source.update(kind="user_message", turn_id=encode_id("tu", turn.id), message_hash=digest(message),
                      operands=operands, result_unit=unit)
    validate_spec(spec)
    source["input_hash"] = digest(spec)
    return {**inputs, "calculation": spec, "calculation_source": source}


def receipt_reference(ports):
    ref = (ports or {}).get("calculation_receipt")
    if isinstance(ref, dict) and all(ref.get(key) for key in ("artifact_id", "version", "content_hash")):
        return ref
    return None


def execute(plan, task, run, stop, sandbox):
    inputs = plan.inputs
    spec = inputs["calculation"]
    source = inputs.get("calculation_source") or {}
    require(plan.source == "direct" and inputs.get("direct_mode") == MODE and task.profile == "leader"
            and not task.skill_binding and source.get("input_hash") == digest(spec),
            "input_fingerprint_mismatch", "纯计算来源或输入指纹不匹配")
    expected = validate_spec(spec)
    if stop():
        raise TurnCancelled()
    kernel = Path(calculation_kernel.__file__).read_text(encoding="utf8")
    path = f"/mnt/data/{run.id.hex}/inputs.json"
    code = kernel + (
        "\nimport json\n"
        f"with open({path!r}, encoding='utf8') as stream:\n"
        "    spec = json.load(stream)['plan_inputs']['calculation']\n"
        "print(evaluate(spec['operation'], spec['values']))"
    )
    result = sandbox(plan.workspace_id, run, {}, None, code, {}, inputs, f"output/{run.id.hex}/calculation")
    if stop():
        raise TurnCancelled()
    require(result.get("exit_code") == 0 and not result.get("truncated")
            and str(result.get("stdout", "")).strip() == expected,
            "output_contract_violation", "沙箱计算输出未通过服务端复算")
    op = spec["operation"]
    unit = source.get("result_unit", "%" if op == "percent_change" else "")
    receipt = {"version": 1, "plan_id": encode_id("pl", plan.id), "task_id": encode_id("tk", task.id),
               "task_run_id": encode_id("tr", run.id), "input_fingerprint": run.input_fingerprint,
               "kernel_hash": digest(kernel), "source": source, "operation": op, "values": spec["values"],
               "result": expected, "unit": unit}
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    if ROOT_OWNER.get():
        receipt.pop('task_id')
        receipt.pop('task_run_id')
        receipt['plan_run_id'] = encode_id('prun', run.id)
    literals = [item["text"] for item in source.get("operands", [])] or spec["values"]
    summary = f"按用户输入 {', '.join(literals)} 计算，{OPERATIONS[op]}为 {expected}{unit}。"
    return {"summary": summary, "calculation_receipt": receipt}, {}, None, None, {}, []
