"""Bundle publication in a caller-owned transaction, with one final batch commit."""
from io import BytesIO
import yaml
from pathlib import PurePosixPath
from sqlalchemy import select, text, update
from finance_multiagent.infrastructure.persistence.models.orchestration import Bundle
from finance_multiagent.infrastructure.persistence.models.orchestration import Skill
from finance_multiagent.infrastructure.persistence.models.orchestration import Workflow
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.serialization import digest
from finance_multiagent.harness.capabilities.skills.bundles import BundleView, SkillView, _title


def bundle_view(row):
    return BundleView(row.name, row.version, row.fingerprint, row.manifest_hash, row.bundle_uri, row.manifest)


def skill_view(row):
    return SkillView(row.status, row.user_selectable, row.kind, row.adapter)


class BundlePublication:
    def __init__(self, session, store, bucket):
        self.session, self.store, self.bucket = session, store, bucket

    def begin(self):
        self.session.execute(text("SELECT pg_advisory_xact_lock(583494)"))

    def install(self, *, name, kind, files, version, manifest, fp, entries, label,
                profiles, needs, selectable, instruction, adapter, workflow):
        bundle = self.session.scalar(select(Bundle).where(Bundle.name == name, Bundle.fingerprint == fp))
        if not bundle:
            prefix = f"skills/{name}/{fp.split(':')[1]}/"
            for path, data in files.items():
                self.store.put_object(self.bucket, prefix + path, BytesIO(data), len(data))
            for old in self.session.scalars(select(Bundle).where(Bundle.name == name, Bundle.status == "current")):
                old.status = "archived"
            bundle = Bundle(
                id=new_uuid(),
                name=name,
                kind=kind,
                version=version,
                fingerprint=fp,
                manifest_hash=digest(manifest),
                bundle_uri="s3://" + self.bucket + "/" + prefix,
                manifest=manifest,
                status="current",
                created_at=now(),
            )
            self.session.add(bundle)
            self.session.flush()
            if workflow:
                self.session.add(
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
            for old in self.session.scalars(select(Bundle).where(Bundle.name == name, Bundle.status == "current")):
                old.status = "archived"
            bundle.status = "current"
        row = self.session.scalar(select(Skill).where(Skill.name == name))
        if row is None:
            row = Skill(id=new_uuid(), name=name)
            self.session.add(row)
        row.current_bundle_id, row.kind, row.description = bundle.id, kind, label
        row.adapter = adapter
        row.workflow_name = name if workflow else None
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

    def retire(self, names):
        self.session.execute(update(Skill).where(Skill.name.in_(names))
                            .values(status="disabled", user_selectable=False))
        self.session.execute(update(Bundle).where(Bundle.name.in_(names), Bundle.status == "current")
                            .values(status="archived"))

    def commit(self):
        self.session.commit()
