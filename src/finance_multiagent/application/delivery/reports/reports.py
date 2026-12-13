"""Compile and check report claims using only the inputs of the submission attempt."""

from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from finance_multiagent.shared.errors import require
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.delivery.reports.evidence import METRICS

SECTIONS = ("投资要点", "公司概况", "财务分析", "盈利预测与假设", "估值", "风险提示", "数据来源与免责声明")
GAP = "未启用估值模型，缺少可核验的模型产物，本次不提供估值结论。"
HANDLER_VERSIONS = {"submit_report": "1.0", "qc": "1.0", "approval": "1.0", "render": "1.0"}
FACT = re.compile(r"\{\{fact:([A-Za-z0-9_.-]+)\}\}")
CITATION = re.compile(r"\{\{cite:([A-Za-z0-9_.-]+(?:,[A-Za-z0-9_.-]+)*)\}\}$")
QUALITATIVE_SCHEMA = 1
LIMITATIONS = {
    "投资要点": "对经营改善或恶化的判断还需要可比期间的数据。",
    "公司概况": "现有资料未覆盖分部经营、客户构成和市场份额。",
    "财务分析": "单期利润不能说明盈利趋势或现金回收情况。",
    "盈利预测与假设": "现有材料不足以验证销量、售价及成本假设，因此本次未给出盈利预测。",
    "估值": GAP,
    "风险提示": "行情与财务报告须按各自时点和披露口径阅读。",
    "数据来源与免责声明": "本报告仅供研究参考，所列信息受披露口径与时点限制。",
}
FINAL = {
    "final_md": "text/markdown",
    "final_docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "final_pdf": "application/pdf",
}


def single_statement(text):
    return "\n" not in text and len([part for part in re.split(r"[。．.！？!?；;]+", text) if part.strip()]) == 1


def compile_report(md, facts, *, evidence=()):
    require(isinstance(md, str) and md.strip(), "submit_blocked", "草稿正文为空")
    # Ordered-list markers carry layout, unlike numeric values within a sentence.
    md = re.sub(r"(?m)^(\s*)\d{1,2}[.)、][ \t]+", r"\1- ", md)
    index = {f["fact_id"]: f for f in facts}
    evidence_ids = {item["request_id"] for item in evidence}

    def remove_repeated_unit(match):
        f = index.get(match[1])
        require(
            f and f["unit"] == match[2], "submit_blocked", "事实标识或手写单位与已绑定事实不符：" + match[1]
        )
        return "{{fact:" + match[1] + "}}"

    md = re.sub(FACT.pattern + r"(元/股|亿元|万元|元|倍|[%％])", remove_repeated_unit, md)
    claims = []

    def sources(key, seen):
        require(key in index and key not in seen, "submit_blocked", "事实依赖无效")
        fact = index[key]
        refs = {fact["request_id"]}
        for parent in fact.get("input_fact_ids", []):
            refs.update(sources(parent, seen | {key}))
        return refs

    def substitute(match):
        key = match[1]
        require(key in index, "submit_blocked", "草稿使用未绑定的事实 " + key)
        f = index[key]
        before = rendered_input[max(0, match.start() - 30) : match.start()]
        require(
            not re.search(
                r"(?:period_end_ms|report_date_ms|披露日(?:期)?|报告期末(?:日期)?|研究日(?:期)?|证券代码)\s*[=:：为]?\s*$",
                before,
                re.I,
            ),
            "submit_blocked",
            "时间或标识字段不可绑定金额或比率",
        )
        claims.append(
            {
                "claim_id": f"c{len(claims) + 1}",
                "fact_ids": [key],
                "value": f["value"],
                "unit": f["unit"],
                "evidence_refs": sorted(sources(key, set())),
            }
        )
        return str(f["value"]) + f["unit"]

    qualitative_claims = []
    section = ""
    cited_lines = []
    for line in md.splitlines():
        text = line.strip()
        if text.startswith("## "):
            section = text[3:].strip()
        elif text and text != LIMITATIONS.get(section):
            numeric = FACT.search(text)
            if numeric:
                fact = index.get(numeric[1])
                require(fact, "submit_blocked", "草稿使用未绑定的事实 " + numeric[1])
                label = METRICS.get(fact.get("metric"), fact.get("metric"))
                valid = (
                    f"- {label}：{numeric[0]}" if label else numeric[0]
                )
                require(text == valid, "submit_blocked", "数值行只能包含绑定的指标名称和事实")
            else:
                ref = CITATION.search(text)
                require(ref, "submit_blocked", "定性陈述缺少冻结引用")
                statement = text[:ref.start()].strip()
                require(single_statement(statement), "submit_blocked", "每条定性陈述都须单独绑定引用")
                refs = set()
                for key in ref[1].split(","):
                    require(key in index or key in evidence_ids, "submit_blocked", "草稿使用未绑定的引用 " + key)
                    refs.update(sources(key, set()) if key in index else [key])
                qualitative_claims.append({"section": section, "text": statement, "evidence_refs": sorted(refs)})
                line = statement
        cited_lines.append(line)
    rendered_input = "\n".join(cited_lines)
    literal = FACT.sub("", rendered_input)
    require(not re.search(r"\d|\{\{|\}\}", literal), "submit_blocked", "数字必须通过已绑定的 fact 占位符引用")
    markdown = FACT.sub(substitute, rendered_input)
    section_pattern = r"^## ([^\n]+)\n([\s\S]*?)(?=^## |\Z)"
    sections = re.findall(section_pattern, md, re.MULTILINE)
    rendered_sections = re.findall(section_pattern, markdown, re.MULTILINE)
    rendered = dict(rendered_sections)
    if rendered_sections:
        require(markdown.lstrip().startswith("## "), "submit_blocked", "正文必须归属于模板章节")
        markdown = "\n\n".join(f"## {title.strip()}\n{body.strip()}" for title, body in rendered_sections)
    return {
        "markdown": markdown,
        "sections": [
            {"title": k.strip(), "body": v.strip(), "rendered": rendered[k].strip()} for k, v in sections
        ],
        "claims": claims,
        "qualitative_schema": QUALITATIVE_SCHEMA,
        "qualitative_claims": qualitative_claims,
    }


def evaluate(doc, facts, verified, model):
    sections = doc["sections"]
    findings = []
    if [s["title"] for s in sections] != list(SECTIONS) or not all(s["body"] for s in sections):
        findings.append("七章必须按模板顺序填写")
    try:
        compiled = compile_report("\n\n".join(f"## {s['title']}\n{s['body']}" for s in sections), facts,
                                  evidence=[{"request_id": key} for key in verified])
        if (doc.get("qualitative_schema") != QUALITATIVE_SCHEMA
                or doc.get("qualitative_claims") != compiled["qualitative_claims"]
                or not doc["markdown"].startswith(compiled["markdown"])
                or [s["rendered"] for s in sections] != [s["rendered"] for s in compiled["sections"]]):
            findings.append("定性陈述与冻结引用不一致")
    except DomainError as error:
        findings.append(error.message)
    valuation = next((s["body"] for s in sections if s["title"] == "估值"), "")
    if valuation != GAP:
        model_facts = set((model or {}).get("fact_ids", []))
        if not model_facts or not model_facts.intersection(FACT.findall(valuation)):
            findings.append("估值结论缺少本次冻结模型的事实引用")
    if not model and re.search(r"目标价|合理价值为|估值明显[偏高低]|每股内在价值为", doc["markdown"]):
        findings.append("无模型时不能给出估值结论")
    index = {f["fact_id"]: f for f in facts}
    mismatches, missing = [], []
    for claim in doc["claims"]:
        key = claim["fact_ids"][0]
        f = index.get(key)
        if not f or f["request_id"] not in verified or any(key not in verified for key in claim["evidence_refs"]):
            missing.append(key)
            continue
        try:
            value, expected = Decimal(str(claim["value"])), Decimal(str(f["value"]))
            valid = (
                value.is_finite()
                and expected.is_finite()
                and abs(value - expected) <= max(Decimal(".01"), abs(expected) * Decimal(".005"))
            )
        except (InvalidOperation, ValueError):
            valid = False
        if not valid or claim["unit"] != f["unit"]:
            mismatches.append(key)
    if not doc["claims"]:
        missing.append("报告没有可溯源的数值声明")
    checks = {
        k: {"ok": not v, "findings": v}
        for k, v in (("report_qc", findings), ("tie_out", mismatches), ("provenance_integrity", missing))
    }
    return {
        "passed": all(c["ok"] for c in checks.values()),
        "checks": checks,
        "findings": findings + mismatches + missing,
    }


def inline_runs(paragraph, text, *, bold=False):
    tokens = re.split(r"(\*\*[^*\n]+\*\*|__[^_\n]+__|(?<!\*)\*[^*\n]+\*(?!\*)|(?<!\w)_[^_\n]+_(?!\w))", text)
    for position, token in enumerate(tokens):
        if not token:
            continue
        emphasis = position % 2 != 0
        strong = emphasis and token[:2] in ("**", "__")
        trim = 2 if strong else 1 if emphasis else 0
        run = paragraph.add_run(token[trim:-trim] if trim else token)
        if bold or strong:
            run.bold = True
        if emphasis and not strong:
            run.italic = True


def table_cells(line):
    return [cell.strip().replace(r"\|", "|")
            for cell in re.split(r"(?<!\\)\|", line.strip().removeprefix("|").removesuffix("|"))]


def add_docx_body(document, markdown):
    lines = iter(markdown.splitlines())
    line = next(lines, None)
    while line is not None:
        text = line.strip()
        line = next(lines, None)
        if not text:
            continue
        if "|" in text and line is not None and "|" in line:
            headings = table_cells(text)
            alignment = table_cells(line)
            if len(headings) == len(alignment) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in alignment):
                table = document.add_table(rows=1, cols=len(headings))
                table.style = "Table Grid"
                for index, cell in enumerate(headings):
                    inline_runs(table.rows[0].cells[index].paragraphs[0], cell, bold=True)
                line = next(lines, None)
                while line is not None and "|" in line:
                    cells = table_cells(line)
                    if len(cells) != len(headings):
                        break
                    cells_row = table.add_row()
                    for index, cell in enumerate(cells):
                        inline_runs(cells_row.cells[index].paragraphs[0], cell)
                    line = next(lines, None)
                continue
        heading = re.fullmatch(r"(#{1,6})\s+(.+)", text)
        bullet = re.fullmatch(r"[-*+]\s+(.+)", text)
        ordered = re.fullmatch(r"\d+[.)]\s+(.+)", text)
        if heading:
            inline_runs(document.add_heading(level=max(1, len(heading[1]) - 1)), heading[2])
        elif bullet or ordered:
            inline_runs(document.add_paragraph(style="List Bullet" if bullet else "List Number"), (bullet or ordered)[1])
        else:
            inline_runs(document.add_paragraph(), text)


def render_docx(template, plan, markdown, docx):
    from docxtpl import DocxTemplate
    from docx import Document

    cover = DocxTemplate(BytesIO(template))
    cover.render(
        {
            "title": plan.title,
            "ticker": plan.inputs["ticker"],
            "as_of": plan.inputs["as_of"],
            "posture": "研究点评",
            "news": "见报告所列来源",
            "disclaimer": "本报告仅供研究参考。",
        },
        autoescape=True,
    )
    cover.save(docx)
    document = Document(docx)
    add_docx_body(document, markdown)
    document.save(docx)


def render_formats(template, plan, markdown):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        docx = root / "report.docx"
        render_docx(template,plan,markdown,docx)
        subprocess.run(
            [
                "libreoffice",
                "-env:UserInstallation=" + (root / "profile").as_uri(),
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(root),
                str(docx),
            ],
            check=True,
            timeout=100,
            capture_output=True,
            cwd=root,
        )
        pdf = (root / "report.pdf").read_bytes()
        require(pdf.startswith(b"%PDF-"), "render_failed", "PDF 转换失败")
        return {"final_md": markdown.encode(), "final_docx": docx.read_bytes(), "final_pdf": pdf}
