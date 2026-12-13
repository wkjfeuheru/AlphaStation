"""External cleanup jobs survive deletion of the originating business record."""
import json
import logging

from sqlalchemy import text

from finance_multiagent.infrastructure.persistence.session import session_factory

log = logging.getLogger(__name__)


def enqueue(session, target, kind, manifest=None):
    session.execute(text("""INSERT INTO storage_reclamations(target_id,kind,manifest)
        VALUES (:target,:kind,CAST(:manifest AS jsonb)) ON CONFLICT DO NOTHING"""),
        {"target": target, "kind": kind, "manifest": json.dumps(manifest or {}, default=str)})


def process_one(session):
    # Lock only the cleanup receipt. A crash releases the lock and the idempotent operation can resume.
    job = session.execute(text("""SELECT target_id,kind,manifest FROM storage_reclamations
        WHERE due_at <= now() ORDER BY due_at,target_id,kind LIMIT 1 FOR UPDATE SKIP LOCKED""")).mappings().first()
    if job is None:
        return False
    target, kind, manifest = job["target_id"], job["kind"], job["manifest"]
    keys = {"target": target, "kind": kind}
    try:
        if kind == "sandbox":
            from finance_multiagent.application.runtime import sandbox as sandbox_client
            sandbox_client().release(target)
        else:
            from finance_multiagent.application.workspaces import service as workspaces
            if kind == "workspace_objects":
                workspaces.purge_object_store(target, manifest["uris"])
            elif kind == "workspace_checkpoints":
                workspaces.purge_checkpoints(manifest["threads"], manifest["runs"], manifest.get("plans", []), manifest.get("tasks", []))
            elif kind == "workspace_files":
                workspaces.purge_files(target, manifest["uploads"], workspaces.policy_from_env())
            else:
                raise ValueError("unknown cleanup operation")
    except Exception as exc:
        keys["error"] = getattr(exc, "code", type(exc).__name__)
        log.warning("Storage cleanup pending for %s %s (%s)", target, kind, keys["error"])
        session.execute(text("""UPDATE storage_reclamations SET attempts=attempts+1, last_error=:error,
            due_at=now()+least(300,power(2,least(attempts+1,9))) * interval '1 second'
            WHERE target_id=:target AND kind=:kind"""), keys)
    else:
        session.execute(text("DELETE FROM storage_reclamations WHERE target_id=:target AND kind=:kind"), keys)
    session.commit()
    return True


def serve(stopping):
    while not stopping.is_set():
        try:
            with session_factory()() as session:
                if process_one(session):
                    continue
        except Exception:
            log.exception("Storage cleanup worker unavailable")
        stopping.wait(2)
