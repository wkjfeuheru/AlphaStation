"""Independent row oracle for synthetic fixture tests. Never passed to the tool client."""

from decimal import Decimal

from .sources import NAMES, SEARCH, fixture


def expected(task):
    table = fixture()
    first = task["nodes"][0]
    op = task["nodes"][-1]["op"]
    rows = []
    for s in task["symbols"]:
        data = table[s]
        if op in ("condition", "growth"):
            growth = Decimal(data[2025]["revenue"]) / data[2024]["revenue"] - 1
            if growth <= (Decimal("0.1") if op == "growth" else 0):
                continue
            value = (
                growth
                if op == "growth"
                else Decimal(data[2025]["cashflow"]) / data[2025]["profit"]
            )
            rows.append(dict(symbol=s, year=2025, value=float(value)))
            continue
        for y in first["years"]:
            fields = first["fields"]
            row = dict(symbol=s, year=y)
            if op == "title":
                row["title"] = (
                    f"{NAMES[s]}{y}年"
                    + ["新闻", "公告", "研报"][SEARCH.index(first["tools"][0])]
                )
            elif op == "ratio":
                row["value"] = float(Decimal(data[y][fields[1]]) / data[y][fields[0]])
            else:
                row.update({k: data[y][k] for k in fields})
            rows.append(row)
    if op in ("condition", "ratio"):
        rows.sort(key=lambda r: -r["value"])
    return rows
