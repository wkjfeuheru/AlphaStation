"""Render exactly one requested format from a frozen, reviewed result."""
import csv
import json
import re
import subprocess
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from finance_multiagent.application.delivery.reports import reports
from finance_multiagent.application.delivery.results.quality import NUMBER
from finance_multiagent.application.delivery.results.quality import decimal
from finance_multiagent.shared.errors import require

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FORMAT_MIME = {"docx": DOCX, "pdf": "application/pdf", "xlsx": XLSX, "csv": "application/zip"}
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
TEMPLATE_VERSION = "delivery.v1"


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _csv_safe(value):
    text = str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")) and not NUMBER.fullmatch(text):
        return "'" + text
    return text


def source_manifest(body, evidence, *, version, content_hash, purpose):
    return {
        "schema_version": 1, "result_version_id": version, "content_hash": content_hash, "purpose": purpose,
        "evidence": evidence,
        "calculation_refs": sorted({claim.calculation for claim in body.claims if claim.calculation}),
        "data_files": [{"file_name": "data/" + table.key + ".csv", "table_id": table.key,
            "columns": [{"name": name, "unit": table.units.get(name), "period": table.period,
                         "type": "decimal_text" if name in table.units else "text_or_decimal",
                         "precision": sorted({claim.precision for claim in body.claims if claim.precision is not None
                             and any(row.column_claims.get(name) == claim.key for row in table.rows)})}
                        for name in table.columns],
            "rows": [{"number": index, "evidence": row.evidence, "field_claims": row.column_claims,
                      "field_evidence": {name: next((claim.evidence for claim in body.claims if claim.key == key), [])
                                         for name, key in row.column_claims.items()}}
                     for index, row in enumerate(table.rows, start=2)]} for table in body.tables],
    }


def _table_matrix(table):
    return [[*table.columns, "证据引用"], *[[*row.values, " ".join(row.evidence)] for row in table.rows]]


def _csv_zip(body, manifest):
    target = BytesIO()
    members = {"sources.json": _json(manifest).encode(), "README.md": (
        "# 数据与来源说明\n\n"
        f"结果版本：{manifest['result_version_id']}\n\n"
        "数据表末列为证据引用，字段口径和来源定位见 sources.json。\n\n"
        + "\n".join(f"- {item['file_name']}："
                     + "，".join(f"{column['name']}（{column['unit'] or '单位未注明'}；{column['period'] or '期间未注明'}）"
                               for column in item["columns"]) for item in manifest["data_files"])
    ).encode()}
    for table, item in zip(body.tables, manifest["data_files"], strict=True):
        output = StringIO(newline="")
        csv.writer(output).writerows([_csv_safe(value) for value in row] for row in _table_matrix(table))
        members[item["file_name"]] = output.getvalue().encode("utf-8-sig")
    with ZipFile(target, "w", ZIP_DEFLATED) as archive:
        for path, data in sorted(members.items()):
            archive.writestr(path, data)
    verify_csv(target.getvalue(), manifest)
    return target.getvalue()


def verify_csv(content, expected):
    with ZipFile(BytesIO(content)) as archive:
        paths = ["sources.json", "README.md", *(item["file_name"] for item in expected["data_files"])]
        require(sorted(archive.namelist()) == sorted(paths) and archive.testzip() is None,
                "render_failed", "CSV 包成员不完整")
        require(json.loads(archive.read("sources.json")) == expected and bool(archive.read("README.md").strip()),
                "render_failed", "CSV 包来源信息与当前结果不一致")
        for item in expected["data_files"]:
            rows = list(csv.reader(StringIO(archive.read(item["file_name"]).decode("utf-8-sig"), newline="")))
            require(len(rows) == len(item["rows"]) + 1 and len(rows[0]) == len(item["columns"]) + 1
                    and all(rows[info["number"]-1][-1] == " ".join(info["evidence"]) for info in item["rows"]),
                    "render_failed", "CSV 包数据与证据映射不一致")


def _xlsx(body, manifest):
    # Inline string cells preserve exact decimals and prevent spreadsheet formula interpretation.
    from xml.etree.ElementTree import Element, SubElement, tostring
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    package = "http://schemas.openxmlformats.org/package/2006/relationships"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    types = "http://schemas.openxmlformats.org/package/2006/content-types"
    content = Element("Types", xmlns=types)
    SubElement(content, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    SubElement(content, "Default", Extension="xml", ContentType="application/xml")
    SubElement(content, "Override", PartName="/xl/workbook.xml", ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml")
    root_relationships = Element("Relationships", xmlns=package)
    SubElement(root_relationships, "Relationship", Id="rId1", Type=office+"/officeDocument", Target="xl/workbook.xml")
    relationships = Element("Relationships", xmlns=package)
    workbook = Element("workbook", {"xmlns": main, "xmlns:r": office})
    sheets = SubElement(workbook, "sheets")
    source_rows = [["结果版本", manifest["result_version_id"]], ["用途", manifest["purpose"]],
                   ["证据", "来源定位"], *[[key, _json(value)] for key, value in manifest["evidence"].items()],
                   ["表", "列", "单位", "期间", "展示精度", "行及字段证据"],
                   *[[item["table_id"], column["name"], column["unit"] or "", column["period"] or "",
                      _json(column["precision"]), ""]
                     for item in manifest["data_files"] for column in item["columns"]],
                   *[[item["table_id"], "行 " + str(row["number"]), "", "", "", _json(row)]
                     for item in manifest["data_files"] for row in item["rows"]]]
    worksheet_data = [("来源说明", source_rows),
                      *[(f"数据{index} {table.key[:22]}", _table_matrix(table)) for index, table in enumerate(body.tables, 1)]]
    target = BytesIO()
    with ZipFile(target, "w", ZIP_DEFLATED) as archive:
        def write(path, node):
            archive.writestr(path, tostring(node, encoding="utf-8", xml_declaration=True))
        for index, (name, matrix) in enumerate(worksheet_data, 1):
            ref = f"rId{index}"
            path = f"worksheets/sheet{index}.xml"
            SubElement(sheets, "sheet", {"name": name, "sheetId": str(index), "r:id": ref})
            SubElement(relationships, "Relationship", Id=ref, Type=office+"/worksheet", Target=path)
            SubElement(content, "Override", PartName="/xl/"+path, ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml")
            sheet = Element("worksheet", xmlns=main)
            data = SubElement(sheet, "sheetData")
            for number, values in enumerate(matrix, 1):
                row = SubElement(data, "row", r=str(number))
                for value in values:
                    cell = SubElement(SubElement(row, "c", t="inlineStr"), "is")
                    SubElement(cell, "t", {"xml:space": "preserve"}).text = CONTROL.sub("", str(value))[:32767]
            write("xl/"+path, sheet)
        write("[Content_Types].xml", content)
        write("_rels/.rels", root_relationships)
        write("xl/_rels/workbook.xml.rels", relationships)
        write("xl/workbook.xml", workbook)
    return target.getvalue()


def _word(body, evidence, version, purpose):
    from docx import Document
    from docx.oxml.ns import qn

    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Noto Sans CJK SC"
    style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Noto Sans CJK SC")
    doc.add_heading("研究成果", 0)
    doc.add_paragraph(f"{version} · {purpose}")
    reports.add_docx_body(doc, CONTROL.sub("", body.summary))
    refs = {key: index for index, key in enumerate(sorted(evidence), 1)}
    for section in body.sections:
        doc.add_heading(CONTROL.sub("", section.title), 1)
        reports.add_docx_body(doc, CONTROL.sub("", section.text))
    if body.claims:
        doc.add_heading("结论与引用", 1)
        for claim in body.claims:
            numbers = "".join(f"[{refs[key]}]" for key in claim.evidence if key in refs)
            method = f"（计算记录 {claim.calculation}）" if claim.calculation else ""
            doc.add_paragraph(CONTROL.sub("", " ".join(x for x in (claim.text, numbers, method) if x)))
    for table in body.tables:
        doc.add_heading(table.key, 2)
        matrix = _table_matrix(table)
        output = doc.add_table(rows=0, cols=len(matrix[0]))
        for values in matrix:
            for cell, value in zip(output.add_row().cells, values, strict=True):
                cell.text = CONTROL.sub("", value)
    for chart in body.charts:
        doc.add_heading(CONTROL.sub("", chart.title), 2)
        table = next(table for table in body.tables if table.key == chart.table)
        x, y = table.columns.index(chart.x), table.columns.index(chart.y)
        points = [(row.values[x], row.values[y],
                   decimal(row.values[y].rstrip("%％").replace(",", "").replace("−", "-"))) for row in table.rows]
        extent = max((abs(value) for _, _, value in points), default=1) or 1
        heading = doc.add_table(rows=0, cols=3)
        for name, raw, value in points:
            size = round(18 * abs(value) / extent)
            bar = ("− " if value < 0 else "　") + "■" * size
            for cell, text in zip(heading.add_row().cells, (name, raw, bar), strict=True):
                cell.text = CONTROL.sub("", text)
        doc.add_paragraph(f"源表 {chart.table} · {chart.x} / {chart.y}")
    doc.add_heading("声明与适用范围", 1)
    doc.add_paragraph(CONTROL.sub("", f"AI 辅助生成。数据截止：{body.disclosures.data_cutoff or '未明确'}。"
                      f"适用范围：{body.disclosures.applicability_scope}。"))
    for item in [*body.assumptions, *body.limitations, *body.disclosures.research_specific_limits]:
        doc.add_paragraph(CONTROL.sub("", item))
    if evidence:
        doc.add_heading("来源清单", 1)
        for key, number in refs.items():
            source = evidence[key]
            doc.add_paragraph(CONTROL.sub("", f"[{number}] {source.get('source') or '来源未注明'}，"
                f"期间 {source.get('period') or '未注明'}，版本 {source.get('version') or '未注明'}，"
                f"位置 {_json(source.get('locator') or '未注明')}（{key}）"))
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def render(format, body, evidence, *, version, content_hash, purpose):
    manifest = source_manifest(body, evidence, version=version, content_hash=content_hash, purpose=purpose)
    mime = FORMAT_MIME[format]
    filename = f"research-{version}.{format}"
    if format == "csv":
        return mime, f"research-{version}.zip", _csv_zip(body, manifest)
    if format == "xlsx":
        return mime, filename, _xlsx(body, manifest)
    document = _word(body, evidence, version, purpose)
    if format == "docx":
        return mime, filename, document
    with TemporaryDirectory() as temporary:
        folder = Path(temporary)
        source = folder / "report.docx"
        source.write_bytes(document)
        subprocess.run(["libreoffice", "-env:UserInstallation=" + (folder/"profile").as_uri(),
                        "--headless", "--convert-to", "pdf", "--outdir", str(folder), str(source)],
                       check=True, timeout=100, capture_output=True, cwd=folder)
        pdf = (folder / "report.pdf").read_bytes()
        require(pdf.startswith(b"%PDF-"), "render_failed", "PDF 文件校验失败")
        return mime, filename, pdf
