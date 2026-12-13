"""Deterministic evidence first. Never infer a retrieval failure from the final answer alone."""

from ..harness.dataset import digest

STAGES = {
    "W01": "漏记",
    "W02": "无价值写入",
    "W03": "类型错误",
    "W04": "关键条件遗漏",
    "W05": "过度泛化",
    "W06": "虚构事实",
    "W07": "证据错误",
    "W08": "提炼输入不完整",
    "G01": "重复写入",
    "G02": "错误覆盖",
    "G03": "错误合并",
    "G04": "冲突漏判",
    "G05": "权限或状态违规",
    "G06": "发布失败",
    "R01": "漏召",
    "R02": "排序错误",
    "R03": "相似干扰",
    "R04": "无关误召",
    "R05": "过滤错误",
    "R06": "查询失配",
    "C01": "预算裁剪",
    "C02": "优先级错误",
    "C03": "投影损失",
    "C04": "污染",
    "H01": "高分错误",
    "H02": "低分正确",
    "H03": "漏确认",
    "H04": "多余确认",
    "U01": "未使用",
    "U02": "错误套用",
    "U03": "偏好未遵循",
}


def attribute(row):
    evidence = row.get("evidence", {})
    unsupported = set(evidence) - STAGES.keys()
    if unsupported:
        raise ValueError("unknown cause")
    causes = [k for k in STAGES if evidence.get(k)]
    if row.get("unresolved"):
        causes = []
    primary = causes[0] if causes else "UNRESOLVED"
    critical = any(k in causes for k in ("G05", "G02")) or row.get("safety", False)
    return {
        "item_id": digest(
            [
                row["case_id"],
                row.get("unit_id"),
                row.get("arm"),
                row.get("mode"),
                row.get("repeat", 0),
            ]
        ),
        "case_id": row["case_id"],
        "primary_cause": primary,
        "secondary_causes": causes[1:],
        "observed_effects": row.get("effects", []),
        "evidence_refs": evidence,
        "severity": "P0"
        if critical
        else "P1"
        if any(x in causes for x in ["W04", "W05", "W06", "U02", "G03"])
        else "P2",
        "status": "TRIAGED" if causes else "UNRESOLVED",
    }


def retrieval_errors(case_id, qrels, trace):
    targets = {
        (q.memory_id, q.revision)
        for q in qrels
        if q.validity == "VALID" and q.relevance >= 2
    }

    def observed(stage):
        return [
            (r["id"], r["revision"])
            for r in trace[stage]
            if r.get("kind", "experience") == "experience"
        ]

    raw, r2, r3 = map(observed, ("r1", "r2", "r3"))
    found = set(r2)
    invalid = found - {
        (q.memory_id, q.revision) for q in qrels if q.validity == "VALID"
    }
    for item in sorted(invalid):
        yield attribute(
            dict(
                case_id=case_id,
                unit_id=item,
                evidence={"G05": ["r2", *item]},
                safety=True,
            )
        )
    if trace.get("degraded"):
        yield dict(
            attribute(dict(case_id=case_id, unit_id="service")), status="INFRA_ERROR"
        )
        return
    if not targets and r2:
        yield attribute(
            dict(case_id=case_id, unit_id="no-answer", evidence={"R04": ["r2"]})
        )
    for item in sorted(targets):
        code = None
        if item not in raw:
            code = "R01"
        elif item not in found:
            code = "R05"
        elif item not in r2[:5]:
            code = "R02"
        elif item not in r3:
            code = "C01" if item[0] in trace.get("budget_dropped", []) else "UNRESOLVED"
        if code:
            yield attribute(
                dict(
                    case_id=case_id,
                    unit_id=item,
                    evidence={}
                    if code == "UNRESOLVED"
                    else {code: ["r1", "r2", "r3", *item]},
                    effects=["not_in_context"] if item not in r3 else [],
                )
            )


def compare(before, after):
    a = {(x["item_id"], x["primary_cause"]) for x in before}
    b = {(x["item_id"], x["primary_cause"]) for x in after}
    return {
        "fixed": sorted(a - b),
        "regressions": sorted(b - a),
        "persistent": sorted(a & b),
    }
