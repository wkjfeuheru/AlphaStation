"""Publish content-addressed skill bundles and resolve historical reads against their manifests."""

import hashlib
from io import BytesIO
from pathlib import Path, PurePosixPath

import yaml
from sqlalchemy import select, text, update
from finance_multiagent.db.orchestration import Bundle, Skill, Workflow
from ..core.domain import DomainError
from ..core.ids import new_uuid
from ..core.infra import bucket_name, object_store
from ..core.clock import now
from finance_multiagent.services.task_graph import digest, require

CATALOG = {
    "evidence_research": (
        "证据研究",
        ["data-research", "data_researcher", "leader"],
        ["data.market", "data.financial", "data.disclosure"],
        False,
        "核对标的、报告期和币种。逐条记录来源、获取时间、时点局限和数值单位。",
    ),
    "macro_research": (
        "宏观研究",
        ["domain-research"],
        ["data.macro", "data.disclosure"],
        True,
        "对照指标口径和发布时间，区分领先与滞后指标。将经济变化与标的敞口逐项关联。",
    ),
    "industry_research": (
        "行业研究",
        ["domain-research", "industry_analyst", "leader"],
        ["data.industry", "data.disclosure"],
        True,
        "从供需、产能与价格核对行业变化，列出能从原始资料复核的观察及适用范围。",
    ),
    "company_research": (
        "公司研究",
        ["domain-research"],
        ["data.disclosure", "data.industry"],
        True,
        "核实公司披露、分部构成和行业对照。区分经营事实、管理层表述与推断。",
    ),
    "financial_analysis": (
        "财务分析",
        ["financial-analysis", "domain-research", "financial_analyst", "leader"],
        [],
        True,
        "从绑定的上游输入核对期间、单位及会计口径。列出计算式、分母、异常值和缺失数据。",
    ),
    "financial_modeling": ("金融建模", ["financial-analysis", "valuation_analyst", "quantitative_analyst", "leader"], [], False, "按冻结输入计算并保留模型文件。"),
    "research_review": ("研究审核", ["review", "reviewer", "risk", "leader"], [], False, "分别核验事实、逻辑和模型，定位证据与具体问题。"),
    "report_comment": ("个股点评", ["leader"], [], True, "按模板组织点评，并保留证据标识。"),
}
LEGACY = {"financial_modeling": "金融分析建模技能包", "report_comment": "专业报告生成技能包"}
# Preserve published fingerprints for historical reads while retiring the former role packs.
RETIRED_ROLE_PACKS = frozenset({
    "source_check", "financial_quality", "industry_structure", "valuation_reasoning",
    "quant_reproducibility", "review_checks", "risk_reasoning",
})
METHODS = set(CATALOG) - {"report_comment", "financial_modeling", "research_review"}
PACK_ROOT = Path(__file__).resolve().parents[1] / "skills"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _read_tree(directory):
    require(directory.is_dir(), "skill_bundle_unavailable", f"技能包目录缺失：{directory.name}")
    return {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in sorted(directory.rglob("*"))
        if p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts
    }


def _header(files):
    raw = files.get("SKILL.md")
    require(raw is not None, "skill_bundle_unavailable", "技能包缺少 SKILL.md")
    text = raw.decode("utf-8-sig")
    require(text.startswith("---"), "skill_bundle_unavailable", "SKILL.md 缺少 frontmatter")
    return yaml.safe_load(text.split("---", 2)[1]) or {}


def _title(raw, fallback):
    for line in raw.decode("utf-8-sig").splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def pack_files(name):
    """组装可独立发布的技能包，包括该包需要的共享计算脚本。"""
    files = _read_tree(PACK_ROOT / name)
    if name == "financial_analysis":
        # Materialize the shared finance kernels inside this independent published bundle.
        for script in ("growth.py", "ratios.py", "io_contract.py"):
            path = "scripts/" + script
            source = PACK_ROOT / "financial_modeling" / path
            require(source.is_file() and not source.is_symlink(), "skill_bundle_unavailable",
                    f"共享计算脚本缺失或无效：{script}")
            files[path] = source.read_bytes()
    header = _header(files)
    return files, str(header.get("version") or "0.1.0"), header


def publish(session):
    store = object_store()
    session.execute(text("SELECT pg_advisory_xact_lock(583494)"))
    for name, (label, profiles, needs, selectable, instruction) in CATALOG.items():
        kind = {"report_comment": "delivery", "research_review": "review"}.get(name, "composite")
        files, version, _header_doc = pack_files(name)
        entries = {p: sha(data) for p, data in sorted(files.items())}
        manifest = {
            "name": name,
            "version": version,
            "kind": kind,
            "allowed_profiles": profiles,
            "required_capabilities": needs,
            "files": entries,
        }
        fp = digest(manifest)
        bundle = session.scalar(select(Bundle).where(Bundle.name == name, Bundle.fingerprint == fp))
        if not bundle:
            prefix = f"skills/{name}/{fp.split(':')[1]}/"
            for path, data in files.items():
                store.put_object(bucket_name(), prefix + path, BytesIO(data), len(data))
            for old in session.scalars(select(Bundle).where(Bundle.name == name, Bundle.status == "current")):
                old.status = "archived"
            bundle = Bundle(
                id=new_uuid(),
                name=name,
                kind=kind,
                version=version,
                fingerprint=fp,
                manifest_hash=digest(manifest),
                bundle_uri="s3://" + bucket_name() + "/" + prefix,
                manifest=manifest,
                status="current",
                created_at=now(),
            )
            session.add(bundle)
            session.flush()
            if name == "report_comment":
                session.add(
                    Workflow(
                        id=new_uuid(),
                        skill_name=name,
                        skill_fingerprint=fp,
                        bundle_uri=bundle.bundle_uri,
                        template_path="workflow.yaml",
                        template_hash=entries["workflow.yaml"],
                        parsed=yaml.safe_load(files["workflow.yaml"]),
                    )
                )
        if bundle.status != "current":
            for old in session.scalars(select(Bundle).where(Bundle.name == name, Bundle.status == "current")):
                old.status = "archived"
            bundle.status = "current"
        row = session.scalar(select(Skill).where(Skill.name == name))
        if row is None:
            row = Skill(id=new_uuid(), name=name)
            session.add(row)
        row.current_bundle_id, row.kind, row.description = bundle.id, kind, label
        row.adapter = "legacy" if name in LEGACY else "native"
        row.workflow_name = name if name == "report_comment" else None
        row.user_selectable, row.allowed_profiles, row.required_capabilities = selectable, profiles, needs
        row.references = [
            {
                "name": PurePosixPath(p).stem,
                "path": p,
                "version": version,
                "description": _title(files[p], PurePosixPath(p).stem),
                "when_to_use": instruction,
            }
            for p in entries
            if p.startswith("references/") and p.endswith(".md")
        ]
    session.execute(update(Skill).where(Skill.name.in_(RETIRED_ROLE_PACKS))
                    .values(status="disabled", user_selectable=False))
    session.execute(update(Bundle).where(Bundle.name.in_(RETIRED_ROLE_PACKS), Bundle.status == "current")
                    .values(status="archived"))
    session.commit()


def find(session, name):
    row = session.scalar(select(Skill).where(Skill.name == name))
    require(row is not None, "not_found", "技能不存在")
    return row


def resolve(session, name, *, fingerprint=None, version=None):
    skill = find(session, name)
    query = select(Bundle).where(Bundle.name == name)
    if fingerprint:
        query = query.where(Bundle.fingerprint == fingerprint)
    if version:
        query = query.where(Bundle.version == version)
    if not version and not fingerprint:
        query = query.where(Bundle.id == skill.current_bundle_id)
    matches = session.scalars(query).all()
    require(matches, "skill_version_unavailable", "找不到该技能版本")
    require(len(matches) == 1, "skill_version_ambiguous", "此版本有多个指纹，请指定 fingerprint")
    return skill, matches[0]


def bind(
    session, name, *, profile=None, mode=None, entry=False, fingerprint=None, version=None, pinned=(), budget=3
):
    skill, bundle = resolve(session, name, fingerprint=fingerprint, version=version)
    require(skill.status == "enabled", "skill_selection_invalid", "技能已停用")
    require(not entry or skill.user_selectable, "skill_not_user_selectable", "技能不可从用户入口选择")
    if profile:
        allowed = (
            (mode == "direct" and name in METHODS or mode == "workflow" and name == "report_comment")
            if profile == "leader"
            else profile in bundle.manifest["allowed_profiles"]
        )
        require(allowed, "skill_load_denied", "画像或执行模式无权加载此技能")
    require(
        isinstance(pinned, (list, tuple))
        and all(isinstance(item, str) for item in pinned)
        and type(budget) is int
        and 1 <= budget <= 8
        and len(pinned) <= budget,
        "skill_reference_budget_exceeded",
        "参考文件预算超限",
    )
    known = {PurePosixPath(p).stem for p in bundle.manifest["files"] if p.startswith("references/")}
    require(set(pinned) <= known, "skill_selection_invalid", "参考文件不属于此版本")
    return {
        "name": name,
        "kind": skill.kind,
        "version": bundle.version,
        "fingerprint": bundle.fingerprint,
        "manifest_hash": bundle.manifest_hash,
        "bundle_uri": bundle.bundle_uri,
        "adapter": skill.adapter,
        "pinned_references": list(pinned),
        "reference_budget": budget,
        "required_capabilities": bundle.manifest["required_capabilities"],
    }


def selection(session, refs):
    if not refs:
        return None
    require(
        isinstance(refs, list) and len(refs) == 1 and isinstance(refs[0], dict),
        "skill_selection_invalid",
        "一次最多选择一个技能",
    )
    ref = refs[0]
    return bind(
        session, ref.get("name"), entry=True, fingerprint=ref.get("fingerprint"), version=ref.get("version")
    )


def read_file(bundle, path):
    require(
        path in bundle.manifest["files"]
        and ".." not in PurePosixPath(path).parts
        and not PurePosixPath(path).is_absolute(),
        "invalid_argument",
        "非法技能文件路径",
    )
    require(
        digest(bundle.manifest) == bundle.fingerprint == bundle.manifest_hash,
        "skill_bundle_unavailable",
        "技能清单校验失败",
    )
    prefix = bundle.bundle_uri.removeprefix("s3://" + bucket_name() + "/")
    try:
        response = object_store().get_object(bucket_name(), prefix + path)
        try:
            raw = response.read()
        finally:
            response.close()
            response.release_conn()
    except Exception as error:
        raise DomainError("skill_bundle_unavailable", "历史技能文件不可读") from error
    require(sha(raw) == bundle.manifest["files"][path], "skill_bundle_unavailable", "技能文件校验失败")
    return raw
