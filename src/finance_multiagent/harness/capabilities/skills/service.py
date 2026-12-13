"""Skill bundle publication and binding, independent of SQL and object storage."""
from pathlib import PurePosixPath
from finance_multiagent.shared.errors import require
from finance_multiagent.shared.serialization import digest
from .bundles import sha


def publish(store, catalog, load_files, metadata, retired):
    store.begin()
    for name, (label, profiles, needs, selectable, instruction) in catalog.items():
        files, version, _header_doc = load_files(name)
        kind, adapter, workflow = metadata(name, files)
        entries = {p: sha(data) for p, data in sorted(files.items())}
        manifest = {"name": name, "version": version, "kind": kind,
                    "allowed_profiles": profiles, "required_capabilities": needs, "files": entries}
        fp = digest(manifest)
        store.install(name=name, kind=kind, files=files, version=version, manifest=manifest,
            fp=fp, entries=entries, label=label, profiles=profiles, needs=needs, selectable=selectable,
            instruction=instruction, adapter=adapter, workflow=workflow)
    store.retire(retired)
    store.commit()


def bind(skill, bundle, name, *, authorized=lambda: True, entry=False, pinned=(), budget=3):
    require(skill.status == "enabled", "skill_selection_invalid", "技能已停用")
    require(not entry or skill.user_selectable, "skill_not_user_selectable", "技能不可从用户入口选择")
    require(authorized(), "skill_load_denied", "画像或执行模式无权加载此技能")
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

