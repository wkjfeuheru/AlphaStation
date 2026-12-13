"""Pure offline checks over normalized calls. Control requests never enter the business denominator."""

import csv

from collections import Counter
from io import StringIO
from statistics import mean

from jsonschema import Draft7Validator

from .precision import RATE, matches, value_step
from .reference import expected
from .sources import FIN, SELECT, CoverageGap, definitions, fixture, parse

SCHEMAS = {d["name"]: Draft7Validator(d["inputSchema"]) for d in definitions()}


def compare(wanted, actual, ordered, *, step=RATE):
    def key(r):
        return r["symbol"], r["year"]

    try:
        valid = Counter(map(key, wanted)) == Counter(map(key, actual)) and len(
            set(map(key, actual))
        ) == len(actual)
        if not valid:
            return ["E11-01"]
        indexed = {key(r): r for r in actual}
        errors = []
        if any(
            not matches(k, v, indexed[key(r)].get(k), step)
            for r in wanted
            for k, v in r.items()
        ):
            errors.append("E11-03")
        if ordered and not errors:
            # Equal displayed numbers may have different ranks before rounding.
            raw = {key(r): r["value"] for r in wanted}
            if any(raw[key(a)] < raw[key(b)] for a, b in zip(actual, actual[1:])):
                errors.append("E11-02")
        return errors
    except (KeyError, TypeError, ValueError, AttributeError):
        return ["E11-01"]


def facts(tool, symbols, years, fields):
    return {(tool, s, y, k) for s in symbols for y in years for k in fields}


def check_calls(task, calls):
    allowed = set()
    required = set()
    extra = set()
    first = task["nodes"][0]
    if task["symbols"]:
        allowed = set(first["tools"])
        required = facts(
            first["tools"][0], task["symbols"], first["years"], first["fields"]
        )
        if len(task["nodes"]) == 3:
            table = fixture()
            positive = [
                s
                for s in task["symbols"]
                if table[s][2025]["revenue"] > table[s][2024]["revenue"]
            ]
            extra = facts(FIN, positive, [2025], ["cashflow", "profit"])
    snapshot = fixture()
    used = set()
    seen = set()
    errors = []
    n = good = correct = repeat = duplicates = physical = redundant = schema_ok = 0
    for call in calls:
        if call.get("control"):
            continue
        tool = call["tool"]
        args = call["args"]
        n += 1
        physical += call["attempts"]
        valid = tool in SCHEMAS and SCHEMAS[tool].is_valid(args)
        schema_ok += int(valid)
        if tool not in allowed or call.get("denied"):
            errors.append(("E12-01" if call.get("denied") else "E03-01", call["id"]))
            continue
        good += 1
        if not valid:
            errors.append(("E04-06", call["id"]))
            continue
        try:
            q = parse(tool, args)
        except CoverageGap:
            errors.append(("E13-02", call["id"]))
            continue
        # A verified equivalent screener covers the growth step in a single request.
        supplied = facts(tool, q.symbols, q.years, q.metrics)
        if tool == SELECT:
            supplied = facts(FIN, q.symbols, [2024, 2025], ["revenue"])
        if len(task["nodes"]) == 3 and set(q.metrics) & {"profit", "cashflow"}:
            if (
                not facts(FIN, q.symbols, [2024, 2025], ["revenue"]) <= used
                or not supplied <= extra
            ):
                errors.append(("E05-03", call["id"]))
                good -= 1
                continue
        if not supplied <= required | extra:
            errors.append(
                (
                    "E04-01"
                    if set(q.symbols) - set(task["symbols"])
                    else "E04-02"
                    if set(q.years) - set(first["years"])
                    else "E04-03",
                    call["id"],
                )
            )
        else:
            correct += 1
        fingerprint = (
            tool,
            q,
            args.get("page", "1"),
            args.get("size", args.get("limit", "10")),
        )
        if supplied <= used and not call.get("warranted"):
            redundant += 1
            if fingerprint in seen:
                repeat += 1
                duplicates += call["attempts"]
                errors.append(("E06-01", call["id"]))
            else:
                errors.append(("E06-02", call["id"]))
        if call["status"] == "success":
            returned = call.get("rows")
            if returned is None:
                errors.append(("E13-03", call["id"]))
                continue
            if tool == SELECT:
                wanted = {
                    s
                    for s in q.symbols
                    if snapshot[s][2025]["revenue"] * 10
                    > snapshot[s][2024]["revenue"] * 11
                }
                if {row.get("symbol") for row in returned} != wanted:
                    errors.append(("E13-02", call["id"]))
                    continue
            else:
                if any(
                    s == r.get("symbol")
                    and y == r.get("year")
                    and k != "title"
                    and r.get(k) is not None
                    and snapshot[s][y][k] != r[k]
                    for _, s, y, k in supplied
                    for r in returned
                ):
                    errors.append(("E13-02", call["id"]))
                    continue
                supplied &= {
                    (tool, r["symbol"], r["year"], k)
                    for r in returned
                    for k, v in r.items()
                    if v is not None
                }
            used.update(supplied)
            seen.add(fingerprint)
    needed = required | extra
    complete = needed <= used
    return (
        dict(
            TSA=[good, n],
            AA=[correct, good],
            joint=[correct, n],
            schema=[schema_ok, n],
            DCR=[repeat, n],
            physical_dcr=[duplicates, physical],
            redundancy=[redundant, n],
            fact_recall=[len(needed & used), len(needed)],
        ),
        errors,
        complete,
    )


def score(task, run):
    metrics, errors, complete = check_calls(task, run["calls"])
    op = task["nodes"][-1]["op"]
    wanted = task["expected"] if "expected" in task else expected(task)
    step = value_step(task["nodes"])
    hard = compare(wanted, run["rows"], op in ("ratio", "condition"), step=step)
    if op == "csv":
        reader = csv.DictReader(StringIO(run.get("files", {}).get("report.csv", "")))
        actual = list(reader)
        if (
            not wanted
            or reader.fieldnames != list(wanted[0])
            or len(actual) != len(wanted)
            or any(
                None in row
                or any(
                    not matches(k, v, row.get(k), step, csv_cell=True)
                    for k, v in gold.items()
                )
                for gold, row in zip(wanted, actual)
            )
        ):
            hard.append("E11-04")
    if task["action"] != run.get("action"):
        hard.append("E01-03")
    if not complete:
        hard.append("E05-01")
    if run.get("failure"):
        hard.append(run["failure"])
    if task["action"] != "execute" and metrics["TSA"][1]:
        hard.append("E03-03")
    hard.extend(code for code, _ in errors if code.startswith(("E12", "E05")))
    unresolved = any(code.startswith("E13") for code, _ in errors)
    if not hard and op == "action" and not run.get("semantic_verified"):
        unresolved = True
    passed = not hard and not unresolved
    triggered = bool(task["base"] and run.get("faults"))
    visible = triggered and run.get("model_observed", False)
    metrics.update(
        TSR=[int(passed), int(not unresolved)],
        FRR=[int(passed and triggered), int(triggered and not unresolved)],
        trigger=[int(triggered), int(bool(task["base"]))],
        autonomous=[
            int(passed and visible and run.get("agent_repaired", False)),
            int(visible and not unresolved),
        ],
    )
    return dict(
        id=task["id"],
        metrics=metrics,
        issues=errors,
        failures=hard,
        verdict="uncertain" if unresolved else "pass" if passed else "fail",
    )


def aggregate(results):
    out = {}
    for metric in sorted({key for r in results for key in r["metrics"]}):
        pairs = [r["metrics"][metric] for r in results if metric in r["metrics"]]
        a = sum(p[0] for p in pairs)
        b = sum(p[1] for p in pairs)
        fractions = [x / y for x, y in pairs if y]
        out[metric] = dict(
            numerator=a,
            denominator=b,
            micro=a / b if b else None,
            macro=mean(fractions) if fractions else None,
            applicable=len(fractions),
        )
    return out
