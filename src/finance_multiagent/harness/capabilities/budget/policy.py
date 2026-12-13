"""Child allocations constrain the same parent ledger, never a second wallet."""
from decimal import Decimal


def validate_child_limits(values):
    if not isinstance(values, dict) or values.keys() - {"tokens", "cost_cny", "tool_calls"}:
        raise ValueError("invalid child budget dimensions")
    for dimension, raw in values.items():
        value = Decimal(str(raw))
        if not value.is_finite() or value <= 0 or (dimension != "cost_cny" and value != int(value)):
            raise ValueError("child budget must contain positive finite limits")
    return {key: str(Decimal(str(value))) for key, value in values.items()}

def assess_budget(used, incoming, warn, limit):
    total = Decimal(used) + Decimal(incoming)
    if total > Decimal(limit):
        return "stop"
    if total >= Decimal(warn):
        return "warn"
    return "ok"


from decimal import ROUND_HALF_UP

def ledger_cost(*, tier, model_name, prompt_tokens, completion_tokens, price_per_mtok, duration_ms):
    tokens = Decimal(prompt_tokens + completion_tokens)
    cost = (tokens / Decimal(1_000_000) * Decimal(price_per_mtok)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    return {
        "model_tier": tier, "model_name": model_name,
        "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
        "duration_ms": duration_ms, "cost_cny": format(cost, "f"),
    }


from decimal import InvalidOperation
from finance_multiagent.shared.errors import DomainError

DIMENSIONS = {"tokens", "cost_cny", "tool_calls", "execution_ms", "recoveries"}

def amounts(values):
    try:
        limit = Decimal(str(values['limit'])) if values.get('limit') is not None else None
        reserve = Decimal(str(values.get('reserve', 0)))
    except InvalidOperation as exc:
        raise DomainError('invalid_argument', '预算额度必须为有效十进制数') from exc
    if not reserve.is_finite() or reserve < 0 or (limit is not None and
            (not limit.is_finite() or limit < reserve)):
        raise DomainError('invalid_argument', '预算配置无效')
    return limit, reserve


def validate_amounts(values):
    if not values or values.keys() - DIMENSIONS:
        raise DomainError("invalid_argument", "请选择有效预算维度")
    result = {}
    for name, raw in values.items():
        value, _ = amounts({"limit":raw})
        if (value is None or value <= 0 or value >= 10**18 or value.as_tuple().exponent < -6
                or (name != "cost_cny" and value != value.to_integral_value())):
            raise DomainError("invalid_argument", "预算额度的精度或范围无效")
        result[name] = value
    return result

