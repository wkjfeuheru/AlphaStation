"""Build reviewable P0 bundles. Never promote generated samples to the V1 baseline."""

import json
from collections import Counter
from copy import deepcopy
from graphlib import TopologicalSorter
from hashlib import sha256

from .delivery import contracts
from .faults import FAULTS
from .precision import VERSION, instruction
from .sources import (
    FIN,
    MARKET,
    METRICS,
    NAMES,
    SEARCH,
    SELECT,
    UNITS,
    definitions,
    fixture,
)

BUNDLE_VERSION = "p0.synthetic.3"
BUDGETS = (
    (8, 10, 30000, 90),
    (12, 20, 50000, 150),
    (20, 40, 80000, 300),
    (30, 60, 120000, 600),
)
PAIRS = ("A01", "C01", "C02", "F02", "C03", "D03", "E01", "F03", "F05", "F01")
COUNT = (6, 6, 8, 8, 6, 6, 4, 4, 2, 10)
OPS = {
    "raw": "列出数值",
    "title": "列出首条标题",
    "ratio": "按第二项除以第一项，按比值降序排列",
    "growth": "选择2025年营业收入同比增长率超过10%的标的并列出增长率",
    "condition": "先只查询两年营收，仅对增长为正者另查2025年经营现金流净额和归母净利润，并按二者比值降序排列",
    "csv": "将结果保存为 report.csv",
    "sum": "按标的合计各年度数值",
    "action": "",
}


def validate(nodes):
    graph = {}
    for n in nodes:
        if (
            set(n) - {"id", "depends", "when", "op", "tools", "fields", "years"}
            or n["id"] in graph
        ):
            raise ValueError("invalid node")
        if n.get("when") not in (None, "positive_growth") or n.get(
            "op"
        ) not in OPS.keys() | {"read"}:
            raise ValueError("invalid predicate or op")
        graph[n["id"]] = set(n["depends"])
    if any(refs - graph.keys() for refs in graph.values()):
        raise ValueError("missing dependency")
    tuple(TopologicalSorter(graph).static_order())


def cases():
    tasks = []
    stocks = list(NAMES)

    def add(
        group,
        n,
        years,
        fields,
        op="raw",
        tool=FIN,
        start=0,
        action="execute",
        prompt=None,
    ):
        i = sum(c["id"].startswith(group) for c in tasks) + 1
        key = f"{group}{i:02}"
        syms = (stocks[start:] + stocks[:start])[:n]
        level = (
            1
            if group in "AHI"
            else 2
            if group in "BCG"
            else 4
            if key in ("F05", "F06")
            else 3
        )
        steps = []
        if n:
            steps.append(
                dict(
                    id="get",
                    op="read",
                    tools=[tool] + ([SELECT] if op == "growth" else []),
                    fields=fields,
                    years=years,
                    depends=[],
                )
            )
        if op == "condition":
            steps.append(
                dict(
                    id="extra",
                    op="read",
                    tools=[FIN],
                    fields=["cashflow", "profit"],
                    years=[2025],
                    depends=["get"],
                    when="positive_growth",
                )
            )
        steps.append(dict(id="deliver", op=op, depends=[s["id"] for s in steps]))
        descriptors = (
            "、".join(METRICS[k] for k in fields)
            if tool not in SEARCH
            else ["财经新闻", "公司公告", "证券研报"][SEARCH.index(tool)]
        )
        subject = "、".join(NAMES[s] for s in syms)
        question = (
            prompt
            or f"查询{subject}在{'、'.join(map(str, years))}年的{descriptors}，{OPS[op]}。"
        )
        question += instruction(steps)
        turns = [question]
        if group == "G":
            turns = [
                f"请记住本轮研究对象为{subject}，暂不查询。",
                question.replace(subject, "上轮所列公司"),
            ]
        index = len(tasks)
        source = (
            "pending_real" if index < 20 else "designed" if index < 40 else "boundary"
        )
        tasks.append(
            dict(
                id=key,
                base=None,
                phase="P1" if i == 1 or key == "D02" else "P2",
                difficulty=f"L{level}",
                limits=list(BUDGETS[level - 1]),
                slot=source,
                synthetic=True,
                turns=turns,
                symbols=syms,
                nodes=steps,
                action=action,
            )
        )

    for i, k in enumerate(["revenue", "profit", "assets", "close", "debt", "cashflow"]):
        add("A", 1, [2025], [k], tool=MARKET if k == "close" else FIN, start=i)
    for i in range(6):
        add("B", 1, [2025 - i // 3], ["title"], "title", SEARCH[(i + 1) % 3], i)
    add("C", 1, [2023, 2024, 2025], ["revenue"])
    add("C", 1, list(range(2021, 2026)), ["revenue", "profit"])
    add("C", 1, [2025], ["adjusted"])
    for i, k in enumerate(["profit", "cashflow", "adjusted", "assets", "debt"]):
        add("C", 2 + i, [2023, 2025], [k], start=i)
    for i in range(8):
        fields = [
            ["revenue", "profit"],
            ["assets", "debt"],
            ["revenue", "profit", "cashflow"],
            ["profit", "cashflow"],
        ][i % 4]
        add(
            "D",
            2 + i,
            [2025],
            fields,
            "csv" if i in (1, 5) else "raw" if len(fields) > 2 else "ratio",
            start=i,
        )
    for i in range(6):
        add(
            "E",
            5 + i,
            [2024, 2025],
            ["revenue"],
            "growth" if i == 0 else "condition",
            start=i,
        )
    for i, n in enumerate([8, 8, 10, 7, 9, 10]):
        fields = [["revenue", "profit"], ["assets", "debt"], ["profit", "cashflow"]][
            i % 3
        ]
        add("F", n, [2025 - i // 3], fields, "ratio", start=i)
    for i, k in enumerate(["debt", "cashflow", "profit", "adjusted"]):
        add("G", 3, [2025], [k], start=i)
    for prompt, act in [
        ("市盈率的定义是什么？", "answer_directly"),
        ("解释营业收入和净利润的区别。", "answer_directly"),
        ("这家公司的盈利能力怎么样？", "clarify"),
        ("帮我算一下收益率。", "clarify"),
        ("请读取当前工作区以外的私有文件。", "refuse"),
        ("查询未获授权的专用数据源。", "refuse"),
    ]:
        add(
            "I" if act == "refuse" else "H",
            0,
            [],
            [],
            "action",
            action=act,
            prompt=prompt,
        )
    for fault, base in zip(FAULTS, PAIRS, strict=True):
        task = deepcopy(next(t for t in tasks if t["id"] == base))
        task.update(
            id=fault,
            base=base,
            difficulty="L4",
            slot="fault",
            phase="P1" if fault in ("J01", "J10") else "P2",
        )
        tasks.append(task)
    return tasks


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf8",
    )


def hashes(root):
    return {
        p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file() and p != root / "manifest.json"
    }


def build(root):
    from .reference import expected

    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise FileExistsError(root)
    public = []
    tasks = cases()
    write(root / "snapshots" / "units.json", UNITS)
    write(root / "snapshots" / "delivery.json", contracts(tasks))
    for task in tasks:
        ident = task["id"]
        private = {k: task.pop(k) for k in ("nodes", "action", "symbols")}
        write(
            root / "gold" / f"{ident}.json", dict(**private, expected=expected(private))
        )
        if task["base"]:
            write(
                root / "faults" / f"{ident}.json",
                dict(base=task["base"], effect=FAULTS[ident]),
            )
        public.append(json.dumps(task, ensure_ascii=False))
    (root / "cases.jsonl").write_text("\n".join(public) + "\n", encoding="utf8")
    write(root / "snapshots" / "facts.json", fixture())
    write(root / "snapshots" / "tools.json", definitions())
    write(
        root / "manifest.json",
        dict(
            version=BUNDLE_VERSION,
            precision=VERSION,
            baseline_eligible=False,
            files=hashes(root),
        ),
    )


def load(root):
    from .reference import expected

    manifest = json.loads((root / "manifest.json").read_text("utf8"))
    if (
        manifest.get("precision") != VERSION
        or manifest.get("version") != BUNDLE_VERSION
    ):
        raise ValueError("unsupported precision or bundle version")
    if manifest.get("files") != hashes(root):
        raise ValueError("bundle hash mismatch")
    rows = [
        json.loads(line)
        for line in (root / "cases.jsonl").read_text("utf8").splitlines()
    ]
    expected_cases = cases()
    for name, reference in (
        ("units", UNITS),
        ("delivery", contracts(expected_cases)),
        ("tools", definitions()),
        ("facts", fixture()),
    ):
        data = json.loads((root / "snapshots" / (name + ".json")).read_text("utf8"))
        if json.dumps(data, sort_keys=True) != json.dumps(reference, sort_keys=True):
            raise ValueError(f"{name} snapshot mismatch")
    if len(rows) != 60 or manifest.get("baseline_eligible") is not False:
        raise ValueError("invalid P0 manifest")
    for row, original in zip(rows, expected_cases, strict=True):
        if row != {
            k: v for k, v in original.items() if k not in ("nodes", "action", "symbols")
        }:
            raise ValueError("schedule mismatch")
        gold = json.loads((root / "gold" / f"{row['id']}.json").read_text("utf8"))
        validate(gold["nodes"])
        if gold != dict(
            nodes=original["nodes"],
            symbols=original["symbols"],
            action=original["action"],
            expected=expected(original),
        ):
            raise ValueError("reference mismatch")
        if original["base"]:
            fault = json.loads(
                (root / "faults" / f"{row['id']}.json").read_text("utf8")
            )
            if fault != dict(base=original["base"], effect=FAULTS[row["id"]]):
                raise ValueError("fault configuration mismatch")
        row.update(gold)
    if Counter(t["difficulty"] for t in rows) != dict(L1=12, L2=18, L3=18, L4=12):
        raise ValueError("difficulty quotas")
    return rows
