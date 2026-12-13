"""Five canonical ratios; missing/zero/negative denominators are errors."""

from decimal import localcontext
from io_contract import cli, comparable, number, positive, scalar
from growth import reporting_period

INPUTS = {
    "gross_margin": ("revenue", "cost"),
    "net_margin": ("net_profit", "revenue"),
    "roe": ("net_profit", "begin_equity", "end_equity"),
    "roa": ("net_profit", "begin_assets", "end_assets"),
    "debt_ratio": ("total_liabilities", "total_assets"),
}


def calculate(kind, inputs):
    if kind not in INPUTS or set(inputs) != set(INPUTS[kind]):
        raise ValueError("Missing or unexpected ratio inputs")
    items = [inputs[k] for k in INPUTS[kind]]
    comparable(items, ("entity", "unit", "currency", "basis"))
    periods = [reporting_period(item["context"]["period"], item["context"]["basis"]) for item in items]
    if kind in {"roe", "roa"}:
        profit, opening, closing = periods
        if (profit.granularity != "year" or opening.year != profit.year - 1 or closing.year != profit.year
                or opening.last_quarter != 4 or closing.last_quarter != 4):
            raise ValueError("Annual profit and beginning/end annual balances required")
    elif kind == "debt_ratio":
        if len({(p.year, p.last_quarter) for p in periods}) != 1:
            raise ValueError("Balance sheet dates differ")
    elif len(set(periods)) != 1:
        raise ValueError("Ratio periods differ")
    with localcontext() as ctx:
        ctx.prec = 28
        a = [number(item) for item in items]
        if kind == "gross_margin":
            result = (a[0] - a[1]) / positive(a[0])
        elif kind in {"roe", "roa"}:
            result = a[0] / positive((a[1] + a[2]) / 2)
        else:
            result = a[0] / positive(a[1])
        return scalar(result, items[0]["context"])


if __name__ == "__main__":
    cli(calculate)
