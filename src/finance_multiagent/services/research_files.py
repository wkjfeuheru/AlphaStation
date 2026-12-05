"""Frozen file versions, explicit knowledge promotion, and per-location parsing."""
import csv
from io import BytesIO, StringIO
from pathlib import PurePosixPath
from zipfile import ZipFile, BadZipFile
from xml.etree import ElementTree

from sqlalchemy import select

from finance_multiagent.db.knowledge import EvidenceItem, FileBinding, KnowledgeAsset, ProcessingRecord
from finance_multiagent.db.models import File, Plan
from ..core.domain import DomainError
from ..core.ids import decode_id, encode_id, new_uuid
from ..core.clock import now
from finance_multiagent.services.execution_state import TERMINAL
from finance_multiagent.services.task_graph import digest, require

PARSER_VERSION = "s5-ocr-v2"
MAX_BYTES = 8 * 1024 * 1024
MAX_ITEMS = 500


def file_for(session,workspace,file_id,*,lock=False):
    from finance_multiagent.services.access import parse_id
    row = session.get(File,parse_id("file",file_id),with_for_update=lock,populate_existing=lock)
    require(row and row.workspace_id==workspace and not row.removed_at and row.sha256,
            "not_found","文件不存在或版本不再可用")
    return row


def binding_view(item, file):
    return {"id":encode_id("fb",item.id),"file_id":encode_id("file",item.file_id),"name":file.name,
            "sha256":item.file_hash,"status":"detached" if item.detached_at else "active"}


def attach(session,plan,file_id,*,expected=None):
    require(plan.execution_status not in TERMINAL | {"CANCELLING"}, "state_conflict","研究已结束")
    file = file_for(session,plan.workspace_id,file_id,lock=True)
    require(expected in (None,file.sha256),"input_fingerprint_mismatch","文件版本已变化")
    row = session.scalar(select(FileBinding).where(FileBinding.plan_id==plan.id,FileBinding.file_id==file.id,
                                                   FileBinding.detached_at.is_(None)))
    if row is None:
        row = FileBinding(id=new_uuid(),workspace_id=plan.workspace_id,plan_id=plan.id,file_id=file.id,
                          file_hash=file.sha256,created_at=now())
        session.add(row)
        session.flush()
    saved = {"file_id":file_id,"sha256":file.sha256,"name":file.name,"mime":file.mime,"size":file.size_bytes}
    attachments = plan.inputs.get("attachments",[])
    if not any(isinstance(entry,dict) and entry.get("file_id")==file_id for entry in attachments):
        plan.inputs = {**plan.inputs,"attachments":[*attachments,saved]}
    return binding_view(row,file)


def detach(session,plan,row):
    require(plan.execution_status not in TERMINAL | {"CANCELLING"}, "state_conflict","研究已结束")
    if not row.detached_at:
        row.detached_at = now()
        key = encode_id("file",row.file_id)
        plan.inputs = {**plan.inputs,"attachments":[item for item in plan.inputs.get("attachments",[])
             if (item.get("file_id") if isinstance(item,dict) else item)!=key]}


def asset_view(row,file):
    return {"id":encode_id("kb",row.id),"file_id":encode_id("file",file.id),"name":file.name,
            "sha256":row.file_hash,"status":"archived" if row.archived_at else "active"}


def promote(session,workspace,actor,file_id,expected):
    file = file_for(session,workspace,file_id,lock=True)
    require(file.origin=="upload" and file.sha256==expected,"permission_denied","仅可保存具有明确版本的工作区上传材料")
    from finance_multiagent.db.knowledge import CleanupJob
    blocked = session.scalar(select(CleanupJob.id).where(CleanupJob.kind=="asset",CleanupJob.target_id==file.id,
                                                         CleanupJob.state=="pending").limit(1))
    require(not blocked,"state_conflict","文件正在清理")
    row = session.scalar(select(KnowledgeAsset).where(KnowledgeAsset.workspace_id==workspace,
                                       KnowledgeAsset.file_id==file.id,KnowledgeAsset.archived_at.is_(None)))
    if row is None:
        row = KnowledgeAsset(id=new_uuid(),workspace_id=workspace,file_id=file.id,file_hash=file.sha256,
                             created_by=actor,created_at=now())
        session.add(row)
        session.flush()
    return row,file


def search_assets(session,workspace,query="",*,include_archived=False):
    statement = (select(KnowledgeAsset,File).join(File,File.id==KnowledgeAsset.file_id)
        .where(KnowledgeAsset.workspace_id==workspace,
               File.workspace_id==workspace,File.removed_at.is_(None),File.sha256==KnowledgeAsset.file_hash))
    if not include_archived:
        statement = statement.where(KnowledgeAsset.archived_at.is_(None))
    if query:
        statement = statement.where(File.name.icontains(query[:120],autoescape=True))
    return [asset_view(row,file) for row,file in session.execute(statement
                .order_by(KnowledgeAsset.created_at.desc(),KnowledgeAsset.id).limit(60))]


def _entries_pdf(raw):
    from pypdf import PdfReader
    from time import monotonic
    from .page_ocr import extract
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


def parse(session,plan,file_id):
    from itertools import islice
    from finance_multiagent.services.workspace_files import verified_stream
    require(any(isinstance(item,dict) and item.get("file_id")==file_id for item in plan.inputs.get("attachments",[])),
            "permission_denied","文件未绑定至研究")
    file = file_for(session,plan.workspace_id,file_id,lock=True)
    require(file.size_bytes is not None and file.size_bytes<=MAX_BYTES,"payload_too_large","单次解析限 8 MiB")
    existing = session.scalar(select(ProcessingRecord).where(ProcessingRecord.plan_id==plan.id,
        ProcessingRecord.file_id==file.id,ProcessingRecord.input_hash==file.sha256,ProcessingRecord.parser_version==PARSER_VERSION))
    if existing:
        rows = list(session.scalars(select(EvidenceItem).where(EvidenceItem.processing_id==existing.id)
                      .order_by(EvidenceItem.ordinal)))
        return existing,rows
    from pypdf.errors import PdfReadError
    with verified_stream(session,plan.workspace_id,file_id,file.sha256) as (_, stream):
        raw = stream.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES,"payload_too_large","单次解析限 8 MiB")
    suffix = PurePosixPath(file.name).suffix.lower()
    parser = {".pdf":_entries_pdf,".csv":_entries_csv,".xlsx":_entries_excel}.get(suffix)
    try:
        entries = list(islice(parser(raw),MAX_ITEMS+1)) if parser else []
    except (PdfReadError,BadZipFile,ElementTree.ParseError,KeyError,ValueError,csv.Error,UnicodeError):
        entries = []
    status = "needs_review" if not entries or any(entry.get("missing") for entry in entries) else "ready"
    if len(entries)>MAX_ITEMS:
        entries = entries[:MAX_ITEMS]
        status = "partial"
    record = ProcessingRecord(id=new_uuid(),workspace_id=plan.workspace_id,plan_id=plan.id,file_id=file.id,
             input_hash=file.sha256,parser_version=PARSER_VERSION,status=status,created_at=now())
    session.add(record)
    session.flush()
    rows = []
    for index,entry in enumerate(entries):
        row = EvidenceItem(id=new_uuid(),workspace_id=plan.workspace_id,plan_id=plan.id,provenance_id=None,
            file_id=file.id,processing_id=record.id,ordinal=index,
            metadata_json={"kind":"file","source_version":file.sha256,"content_hash":digest(entry),
                           "parser_version":PARSER_VERSION,**entry},created_at=now())
        rows.append(row)
    session.add_all(rows)
    session.flush()
    return record,rows


def planner_tools(owner):
    from finance_multiagent.db.session import session_factory
    from finance_multiagent.provenance.evidence import read_item
    from finance_multiagent.services import root_execution,subagents
    from finance_multiagent.services.subagent_tools import wrapped,Search,Read

    def call(payload, operation):
        with session_factory()() as session:
            plan,_ = root_execution.guard(session,owner)
            if operation=="search":
                return search_assets(session,plan.workspace_id,payload.query)
            if operation=="evidence":
                require(payload.ref.startswith("ev_"),"invalid_argument","请输入证据 ID")
                _,item=subagents.material(session,plan,payload.ref)
                return read_item(session,item)
            require("files" in plan.root_spec["tool_grant"].get("capabilities",[]),
                    "permission_denied","研究不具备文件权限")
            parsed,items=parse(session,plan,payload.ref)
            session.commit()
            return {"status":parsed.status,"parser_version":parsed.parser_version,
                    "evidence_ids":[encode_id("ev",item.id) for item in items]}

    return [
        wrapped("knowledge_search","查找当前工作区的已保存知识资产",Search,lambda p:call(p,"search")),
        wrapped("files_parse_evidence","解析本研究已绑定文件并返回证据 ID",Read,lambda p:call(p,"parse")),
        wrapped("evidence_read","读取当前研究已授权的定位证据",Read,lambda p:call(p,"evidence")),
    ]
