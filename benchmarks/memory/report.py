"""Render all views from one score snapshot. No raw answers in HTML."""

import html
import json
from collections import Counter
from ..harness.dataset import write_json, encoded, digest
from .annotation import export_review
from .dataset import rows
from finance_multiagent.harness.runtime.session_logs import sanitize


def jsonlines(path, items):
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("wb") as f:
        for row in items:
            f.write(encoded(row) + b"\n")


def save_review_queue(target, items, name="queue"):
    """Never overwrite a workbook that may already contain the owner's decisions."""
    source, workbook = target / f"{name}.jsonl", target / f"{name}.xlsx"
    if source.exists():
        if list(rows(source)) != items:
            raise ValueError(
                "review queue changed; preserve original and issue a new revision"
            )
    elif workbook.exists() or (target / "reviews.jsonl").exists():
        raise ValueError("missing original review queue")
    else:
        jsonlines(source, items)
    if not workbook.exists():
        export_review(workbook, list(rows(source)))


def render_report(path, metrics, errors, manifest, queue=()):
    path.mkdir(parents=True, exist_ok=True)
    issues = Counter(r["primary_cause"] for r in errors)
    severity = Counter(r["severity"] for r in errors)
    summary = dict(
        version=manifest["version"],
        scope=manifest["scope"],
        counts=dict(issues),
        severity=dict(severity),
        metrics=metrics,
        gate="BLOCKED"
        if severity["P0"]
        else "PENDING_REVIEW"
        if queue or any(r["status"] == "UNRESOLVED" for r in errors)
        else "NOT_CERTIFIED",
    )
    write_json(path / "manifest.json", manifest)
    write_json(path / "summary.json", summary)
    for key, value in metrics.items():
        if key not in (
            "write",
            "retrieval",
            "calibration",
            "hitl",
            "reuse",
            "preference",
        ):
            raise ValueError("unknown metric set")
        write_json(path / "metrics" / f"{key}_metrics.json", value)
    jsonlines(path / "badcases/cases.jsonl", errors)
    write_json(path / "badcases/root_causes.json", dict(issues))
    review = list(queue)
    for e in errors:
        review.append(
            dict(
                item_id=e["item_id"],
                version=digest(e),
                stage="badcase",
                evidence=sanitize(
                    {
                        "case_id": e["case_id"],
                        "cause": e["primary_cause"],
                        "references": e["evidence_refs"],
                    }
                ),
                allowed=[
                    "CONFIRMED",
                    "LABEL_ERROR",
                    "JUDGE_ERROR",
                    "INFRA_ERROR",
                    "UNRESOLVED",
                ],
            )
        )
    save_review_queue(path / "badcases", review, "review_queue")
    lines = [
        "# 长期记忆评测",
        f"范围 {summary['scope']} · {summary['gate']}",
        "未测量的指标不计零。",
    ]
    causes = ["## 异常分布"] + [
        f"- {key}　{count} 例" for key, count in issues.most_common()
    ]
    (path / "badcases/analysis.md").write_text(
        "\n".join(causes) + "\n", encoding="utf8"
    )
    table = []
    for item in errors:
        cells = [item[k] for k in ["case_id", "primary_cause", "severity", "status"]]
        table.append(
            "<tr>"
            + "".join("<td>" + html.escape(str(v)) + "</td>" for v in cells)
            + "</tr>"
        )
    details = json.dumps(metrics, ensure_ascii=False, indent=2, allow_nan=False)
    (path / "report.md").write_text(
        "\n\n".join(lines + causes + ["## 指标", "~~~json\n" + details + "\n~~~"])
        + "\n",
        encoding="utf8",
    )
    page = """<!doctype html><html lang="zh"><meta charset="utf-8"><title>长期记忆评测</title>
    <style>body{max-width:1080px;margin:3em auto;padding:0 16px;color:#193747;font:16px/1.6 system-ui}
    table{width:100%;text-align:left;border-collapse:collapse}td,th{border-bottom:1px solid #ccd;padding:8px}
    input,pre{padding:12px;background:#f0f7f8;border:1px solid #ace;max-width:100%;overflow:auto}
    h1{color:#116359}summary{cursor:pointer}</style><h1>长期记忆评测</h1>"""
    page += (
        "<p>"
        + html.escape(lines[1])
        + "</p><details open><summary>指标与分母</summary><pre>"
        + html.escape(details)
        + "</pre></details>"
    )
    page += (
        '<h2>异常复核</h2><input id="filter" aria-label="筛选" placeholder="按编号、根因、级别或状态筛选"><table><thead><tr><th>用例</th><th>根因</th><th>级别</th><th>状态</th></tr></thead><tbody>'
        + "".join(table)
    )
    page += """</tbody></table><script>document.querySelector('#filter').oninput=function(){
    for(const row of document.querySelectorAll('tbody tr'))row.hidden=!row.textContent.toLowerCase().includes(this.value.toLowerCase())}</script></html>"""
    (path / "report.html").write_text(page, encoding="utf8")
    return summary
