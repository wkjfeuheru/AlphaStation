"""Publish content-addressed skill bundles and resolve historical reads against their manifests."""


from sqlalchemy import select
from finance_multiagent.infrastructure.persistence.models.orchestration import Bundle
from finance_multiagent.infrastructure.persistence.models.orchestration import Skill
from finance_multiagent.infrastructure.storage.objects import bucket_name
from finance_multiagent.infrastructure.storage.objects import object_store
from finance_multiagent.shared.errors import require

from finance_multiagent.agents.skill_catalog import CATALOG
from finance_multiagent.agents.skill_catalog import LEGACY
from finance_multiagent.agents.skill_catalog import RETIRED_ROLE_PACKS
from finance_multiagent.agents.skill_catalog import METHODS
from finance_multiagent.agents.skill_catalog import PACK_ROOT




def _read_tree(directory):
    require(directory.is_dir(), "skill_bundle_unavailable", f"技能包目录缺失：{directory.name}")
    return {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in sorted(directory.rglob("*"))
        if p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts
    }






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
    from finance_multiagent.harness.capabilities.skills.service import publish as publish_bundles
    from finance_multiagent.infrastructure.persistence.skills import BundlePublication
    def metadata(name, files):
        kind = {"report_comment": "delivery", "research_review": "review"}.get(name, "composite")
        return kind, "legacy" if name in LEGACY else "native", name == "report_comment"
    publish_bundles(BundlePublication(session, object_store(), bucket_name()), CATALOG, pack_files, metadata, RETIRED_ROLE_PACKS)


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
    from finance_multiagent.harness.capabilities.skills.service import bind as bind_bundle
    from finance_multiagent.infrastructure.persistence.skills import skill_view, bundle_view
    authorized = lambda: not profile or (
        (mode == "direct" and name in METHODS or mode == "workflow" and name == "report_comment")
        if profile == "leader" else profile in bundle.manifest["allowed_profiles"])
    return bind_bundle(skill_view(skill), bundle_view(bundle), name,
                       authorized=authorized, entry=entry, pinned=pinned, budget=budget)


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
    from finance_multiagent.harness.capabilities.skills.bundles import read_file as read_published
    from finance_multiagent.infrastructure.persistence.skills import bundle_view
    from finance_multiagent.infrastructure.storage.skill_blobs import read_blob
    return read_published(bundle_view(bundle), path, read_blob)

from finance_multiagent.harness.capabilities.skills.bundles import sha, _header
