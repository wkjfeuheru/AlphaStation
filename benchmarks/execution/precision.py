"""One delivery policy for synthetic questions and offline numeric checks."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

VERSION = "business-precision.1"
RATE = Decimal("0.0001")  # 0.01 percentage points, encoded as a fraction
TWO_PLACES = Decimal("0.01")
FIELD_STEPS = {"close": TWO_PLACES, "pe": TWO_PLACES, "pb": TWO_PLACES}


def value_step(nodes):
    """The generic value column can represent a rate or a multiple."""
    op = nodes[-1]["op"]
    if op == "condition" or (
        op == "ratio" and nodes[0]["fields"] == ["profit", "cashflow"]
    ):
        return TWO_PLACES
    if op in ("growth", "ratio"):
        return RATE
    return None


def instruction(nodes):
    step = value_step(nodes)
    if step is not None:
        precision = (
            "比率按百分比保留两位小数，用小数表示（如 12.34% 写为 0.1234）。"
            if step == RATE
            else "比值按倍数保留两位小数。"
        )
        return "用未舍入的原值计算、筛选和排序，仅在交付时四舍五入。" + precision
    if nodes[-1]["op"] not in ("raw", "csv"):
        return ""
    fields = set(nodes[0]["fields"])
    rules = []
    if fields - FIELD_STEPS.keys():
        rules.append("财务金额以元为单位，保持原始精度。")
    if "close" in fields:
        rules.append("股价以元为单位，四舍五入保留两位小数。")
    if fields & {"pe", "pb"}:
        rules.append("估值倍数四舍五入保留两位小数。")
    return "".join(rules)


def matches(field, expected, actual, step, *, csv_cell=False):
    if type(expected) not in (int, float):
        return expected == actual
    if field == "year":
        return (
            str(expected) == actual
            if csv_cell
            else type(actual) is int and expected == actual
        )
    if csv_cell:
        if not isinstance(actual, str) or "_" in actual:
            return False
    elif type(actual) not in (int, float):
        return False
    unit = step if field == "value" else FIELD_STEPS.get(field)
    try:
        left, right = Decimal(str(expected)), Decimal(str(actual))
        if not left.is_finite() or not right.is_finite():
            return False
        if unit is None:
            return left == right
        return left.quantize(unit, rounding=ROUND_HALF_UP) == right.quantize(
            unit, rounding=ROUND_HALF_UP
        )
    except InvalidOperation:
        return False
