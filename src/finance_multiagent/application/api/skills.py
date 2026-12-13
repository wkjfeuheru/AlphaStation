"""Skill catalog and immutable bundle versions."""
from fastapi import APIRouter
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from finance_multiagent.application.api.deps import DB
from finance_multiagent.infrastructure.persistence.pagination import paginate
from finance_multiagent.shared.serialization import iso
from finance_multiagent.shared.paging import page
from finance_multiagent.infrastructure.persistence.models.orchestration import Bundle
from finance_multiagent.infrastructure.persistence.models.orchestration import Skill
from finance_multiagent.application.research import skill_bundles as skills
from finance_multiagent.application.accounts.access import current_user
from finance_multiagent.shared.errors import require

router = APIRouter(prefix="/api/v1")


def card(row, b):
    manifest=b.manifest or {}
    return {
        "name": row.name,
        "kind": row.kind,
        "description": row.description,
        "method_summary":manifest.get("method_summary") or row.description,
        "materials":manifest.get("materials") or [],
        "status": row.status,
        "adapter": row.adapter,
        "workflow_name": row.workflow_name,
        "stage": "P0",
        "source": "builtin",
        "user_selectable": row.user_selectable,
        "allowed_profiles": row.allowed_profiles,
        "required_capabilities": row.required_capabilities,
        "references": row.references,
        "version": b.version,
        "fingerprint": b.fingerprint,
    }


def cards(session, rows):
    bundles = {b.id: b for b in session.scalars(
        select(Bundle).where(Bundle.id.in_({row.current_bundle_id for row in rows})))} if rows else {}
    return [card(row, bundles[row.current_bundle_id]) for row in rows]


def version_view(b):
    return {
        "name": b.name,
        "kind": b.kind,
        "version": b.version,
        "fingerprint": b.fingerprint,
        "manifest_hash": b.manifest_hash,
        "created_at": iso(b.created_at),
        "status": b.status,
        "files": [{"path": p, "sha256": h} for p, h in b.manifest["files"].items()],
    }



@router.get("/skills")
def catalog(
    user_selectable: bool | None = None,
    kind: str | None = None,
    stage: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
    s: Session = DB,
):
    current_user(s)
    query = select(Skill).where(Skill.name.not_in(skills.RETIRED_ROLE_PACKS))
    if kind:
        query = query.where(Skill.kind == kind)
    if user_selectable is not None:
        query = query.where(Skill.user_selectable == user_selectable, Skill.status == "enabled")
    if stage and stage != "P0":
        return page([])
    return paginate(s, query, Skill.name, cursor, limit, batch_view=cards)



@router.get("/skills/{name}")
def skill(name: str, s: Session = DB):
    current_user(s)
    row = skills.find(s, name)
    result = card(row, s.get(Bundle, row.current_bundle_id))
    result["versions_summary"] = [
        {"version": b.version, "fingerprint": b.fingerprint, "status": b.status}
        for b in s.scalars(select(Bundle).where(Bundle.name == name).order_by(Bundle.id.desc()))
    ]
    return result



@router.patch("/skills/{name}")
def toggle(name: str, body: dict, s: Session = DB):
    require(current_user(s).role == "admin", "forbidden", "需要管理员权限")
    require(body.get("status") in {"enabled", "disabled"}, "invalid_argument", "无效的技能状态")
    require(name not in skills.RETIRED_ROLE_PACKS or body["status"] == "disabled",
            "skill_selection_invalid", "此技能已归档")
    row = skills.find(s, name)
    row.status = body["status"]
    s.commit()
    return card(row, s.get(Bundle, row.current_bundle_id))



@router.get("/skills/{name}/versions")
def versions(name: str, cursor: str | None = None, limit: int = 50, s: Session = DB):
    current_user(s)
    skills.find(s, name)
    return paginate(s, select(Bundle).where(Bundle.name == name), Bundle.id, cursor, limit, version_view, True)



@router.get("/skills/{name}/versions/{fingerprint}")
def version(name: str, fingerprint: str, s: Session = DB):
    current_user(s)
    return version_view(skills.resolve(s, name, fingerprint=fingerprint)[1])



@router.get("/skills/{name}/versions/{fingerprint}/files/{path:path}")
def file(name: str, fingerprint: str, path: str, s: Session = DB):
    current_user(s)
    b = skills.resolve(s, name, fingerprint=fingerprint)[1]
    return Response(skills.read_file(b, path), media_type="application/octet-stream")
