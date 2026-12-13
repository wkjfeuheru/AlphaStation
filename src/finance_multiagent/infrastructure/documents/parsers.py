"""Bounded document decoders; no research state or persistence."""
import csv
from io import BytesIO, StringIO
from pathlib import PurePosixPath
from zipfile import ZipFile
from xml.etree import ElementTree
from finance_multiagent.shared.errors import require
MAX_BYTES = 8 * 1024 * 1024
MAX_ITEMS = 500


def _entries_pdf(raw):
    from pypdf import PdfReader
    from time import monotonic
    from finance_multiagent.infrastructure.documents.ocr import extract
    deadline = monotonic() + 25
    reader = PdfReader(BytesIO(raw))
    for number,page in enumerate(reader.pages[:MAX_ITEMS+1],1):
        content = page.extract_text() or ""
        if not content.strip():
            scanned = extract(raw, number, deadline) if monotonic() < deadline else None
            yield {"locator":{"page":number}, "excerpt":scanned, "extraction":"tesseract.v1",
                   "missing":["requires_ocr_review" if scanned else "needs_ocr"]}
            continue
        for offset in range(0,len(content),2000):
            yield {"locator":{"page":number,"offset":offset}, "excerpt":content[offset:offset+2000]}


def _entries_csv(raw):
    for ordinal,row in enumerate(csv.reader(StringIO(raw.decode("utf-8-sig")),strict=True),1):
        excerpt = [cell[:250] for cell in row[:100]]
        yield {"locator":{"row":ordinal}, "cells":excerpt,
               "missing":["truncated_cells"] if excerpt!=row else []}


def _read_zip_xml(archive,name):
    member = archive.getinfo(name)
    require(member.file_size<=MAX_BYTES,"payload_too_large","表格解包超过限制")
    text = archive.read(member)
    require(b"<!DOCTYPE" not in text.upper(),"invalid_argument","不允许表格外部文档依赖")
    return ElementTree.fromstring(text)


def _entries_excel(raw):
    with ZipFile(BytesIO(raw)) as archive:
        if "xl/sharedStrings.xml" in archive.namelist():
            shared = ["".join(n.itertext()) for n in _read_zip_xml(archive,"xl/sharedStrings.xml").findall("{*}si")]
        else:
            shared = []
        relations = {r.get("Id"):r.get("Target","") for r in
                     _read_zip_xml(archive,"xl/_rels/workbook.xml.rels").findall("{*}Relationship")
                     if r.get("TargetMode")!="External"}
        rel_id = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
        for sheet in _read_zip_xml(archive,"xl/workbook.xml").findall(".//{*}sheet")[:32]:
            target = relations.get(sheet.get(rel_id),"")
            path = "xl/"+target if not target.startswith("/") else target.lstrip("/")
            if not target or not path.startswith("xl/worksheets/") or ".." in PurePosixPath(path).parts:
                continue
            tree = _read_zip_xml(archive,path)
            for cell in tree.findall(".//{*}c"):
                locator = {"sheet":sheet.get("name"),"cell":cell.get("r")}
                value = cell.findtext("{*}v")
                if cell.get("t")=="s" and value and value.isdigit() and int(value)<len(shared):
                    value = shared[int(value)]
                elif cell.get("t")=="inlineStr":
                    inline = cell.find("{*}is")
                    value = "".join(inline.itertext()) if inline is not None else None
                yield {"locator":locator,"raw_value":value[:2000] if value is not None else None,
                       "missing":["requires_formula_recalculation"] if cell.find("{*}f") is not None else []}

