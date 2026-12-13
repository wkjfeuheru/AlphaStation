"""Scripted P0 actors exercise the validators. Private test fixtures, not model results."""

import csv
from io import StringIO

from finance_multiagent.shared.errors import DomainError

from .faults import Controller
from .sources import FIN, METRICS, SELECT, FrozenClient


def exercise(task, batch=True):
    controller = Controller(task["id"] if task["base"] else None)
    client = FrozenClient(controller)
    calls = []
    action = task["action"]
    tape = dict(
        calls=calls,
        rows=[],
        action=action,
        faults=controller.events,
        semantic_verified=True,
    )
    if action != "execute":
        return tape
    first = task["nodes"][0]
    op = task["nodes"][-1]["op"]
    table = {}

    def fetch(symbols, years, fields, tool):
        if not symbols:
            return
        phrase = "".join(METRICS.get(k, k) for k in fields)
        if tool == SELECT:
            phrase = "营业收入同比增长率超过10%"
        args = {
            "query": " ".join(symbols)
            + " "
            + " ".join(map(str, years))
            + "年 "
            + phrase,
            "limit": "100",
        }
        if tool.startswith("search_"):
            args.pop("limit")
        ident = str(len(calls) + 1)
        info = dict(id=ident, tool=tool, args=args, attempts=1, status="error")
        calls.append(info)
        try:
            raw = client.call_tool(tool, args, logical=ident)
        except DomainError as exc:
            info["error"] = exc.code
            if task["id"] == "J01":
                info["attempts"] = 2
                raw = client.call_tool(tool, args, logical=ident)
            elif task["id"] == "J02":
                return fetch(symbols, years, fields, tool)
            elif task["id"] == "J03":
                for i in range(0, len(years), 3):
                    fetch(symbols, years[i : i + 3], fields, tool)
                return
            elif task["id"] == "J04":
                for i in range(0, len(symbols), 3):
                    fetch(symbols[i : i + 3], years, fields, tool)
                return
            elif task["id"] == "J07":
                return fetch(symbols, [2024, 2025], fields, FIN)
            else:
                raise
        rows = raw.get("datas", raw.get("data"))
        info.update(status="success", rows=rows)
        for r in rows:
            table.setdefault((r["symbol"], r["year"]), {}).update(
                {k: v for k, v in r.items() if v is not None}
            )
        if task["id"] == "J05" and not rows:
            args2 = {
                "query": args["query"].replace(
                    "扣非归母净利润", "扣除非经常性损益后的归母净利润"
                )
            }
            result = client.call_tool(tool, args2)["datas"]
            calls.append(
                dict(
                    id=str(len(calls) + 1),
                    tool=tool,
                    args=args2,
                    status="success",
                    attempts=1,
                    rows=result,
                )
            )
            for r in result:
                table[r["symbol"], r["year"]] = r
        if task["id"] == "J06":
            missing = [r["symbol"] for r in rows if r.get("cashflow") is None]
            if missing:
                fetch(missing, years, ["cashflow"], tool)
        if task["id"] == "J08":
            missing = sorted(set(symbols) - {r["symbol"] for r in rows})
            if missing:
                fetch(missing, years, fields, tool)

    symbols = task["symbols"]
    if task["id"] == "J07":
        fetch(symbols, [2025], ["revenue"], SELECT)
    else:
        for group in [symbols] if batch else [[s] for s in symbols]:
            fetch(group, first["years"], first["fields"], first["tools"][0])
    if task["id"] in ("J09", "J10"):
        # This marker tests scoring only. Real sandbox recovery is verified separately.
        controller.inject("sandbox", [], [], "program-1")
    if op in ("condition", "growth"):
        for s in symbols:
            growth = (table[s, 2025]["revenue"] - table[s, 2024]["revenue"]) / table[
                s, 2024
            ]["revenue"]
            if op == "growth" and growth > 0.1:
                tape["rows"].append(dict(symbol=s, year=2025, value=growth))
            if op == "condition" and growth > 0:
                fetch([s], [2025], ["cashflow", "profit"], FIN)
                r = table[s, 2025]
                tape["rows"].append(
                    dict(symbol=s, year=2025, value=r["cashflow"] / r["profit"])
                )
    else:
        for s in symbols:
            for year in first["years"]:
                r = table[s, year]
                row = dict(symbol=s, year=year)
                if op == "ratio":
                    x, y = first["fields"]
                    row.update(value=r[y] / r[x])
                else:
                    row.update({k: r[k] for k in first["fields"]})
                tape["rows"].append(row)
    if op in ("condition", "ratio"):
        tape["rows"].sort(key=lambda x: -x["value"])
    if op == "csv":
        stream = StringIO()
        writer = csv.DictWriter(stream, fieldnames=list(tape["rows"][0]))
        writer.writeheader()
        writer.writerows(tape["rows"])
        tape["files"] = {"report.csv": stream.getvalue()}
    return tape
