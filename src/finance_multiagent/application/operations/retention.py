"""Age-based cleanup. Asset records and replayable business events have separate lifecycles."""
from datetime import timedelta
from os import environ
from sqlalchemy import text

from finance_multiagent.application.operations.release import permit_work


def days(setting, default):
    value = int(environ.get(setting, default))
    if value < 1:
        raise ValueError(f"{setting} must be positive")
    return value


def database(session, stamp):
    if not permit_work(session) or not session.scalar(text("SELECT pg_try_advisory_xact_lock(98342176)")):
        return False
    plans = session.scalars(text("""
        SELECT p.id FROM plans p WHERE p.ended_at < :cutoff
        AND p.execution_status IN ('SUCCEEDED','FAILED','CANCELLED')
        AND NOT EXISTS (SELECT FROM retired_checkpoints r WHERE r.plan_id=p.id)
        AND NOT EXISTS (SELECT FROM result_versions r WHERE r.plan_id=p.id)
        AND NOT EXISTS (SELECT FROM recovery_contexts r WHERE r.plan_id=p.id AND
                        jsonb_array_length(to_jsonb(r.unresolved_call_ids)) > 0)
        ORDER BY p.ended_at,p.id LIMIT 32 FOR UPDATE OF p SKIP LOCKED
    """), {"cutoff":stamp-timedelta(days=days("FMA_CHECKPOINT_DAYS",30))}).all()
    for plan in plans:
        prefixes = [f"plan:{plan}:%"] + [f"subagent:{task}:v%" for task in session.scalars(
            text("SELECT id FROM tasks WHERE plan_id=:plan"), {"plan":plan})]
        keys = [f"task:{run}" for run in session.scalars(text("SELECT r.id FROM task_runs r JOIN tasks t "
                "ON r.task_id=t.id WHERE t.plan_id=:plan"), {"plan":plan})]
        session.execute(text("DELETE FROM agent_checkpoints WHERE namespace = ANY(:keys) "
                             "OR namespace LIKE ANY(:prefixes)"), {"keys": keys, "prefixes": prefixes})
        for table in ("checkpoint_writes","checkpoint_blobs","checkpoints"):
            if session.scalar(text("SELECT to_regclass(:name)"),{"name":f"langgraph.{table}"}):
                session.execute(text(f"DELETE FROM langgraph.{table} WHERE thread_id = ANY(:keys) "
                        "OR thread_id LIKE ANY(:prefixes)"), {"keys":keys,"prefixes":prefixes})
        session.execute(text("DELETE FROM research_context_snapshots WHERE plan_id=:id"), {"id":plan})
        session.execute(text("INSERT INTO retired_checkpoints(plan_id,retired_at) VALUES (:id,:stamp)"),
                        {"id":plan,"stamp":stamp})
    # Older audit entries do not consistently carry a research id. Protect the whole workspace
    # when any retained result or active research may depend on its audit trail.
    session.execute(text("""
        WITH expired AS (DELETE FROM audit_logs WHERE id IN (SELECT a.id FROM audit_logs a WHERE a.created_at < :cutoff
          AND NOT EXISTS (SELECT FROM result_versions r WHERE r.workspace_id=a.workspace_id OR r.id=a.target_id)
          AND NOT EXISTS (SELECT FROM plans p WHERE p.workspace_id=a.workspace_id
                          AND p.ended_at IS NULL)
          AND NOT EXISTS (SELECT FROM turns t WHERE t.workspace_id=a.workspace_id AND t.status IN ('queued','running'))
          ORDER BY a.created_at,a.id LIMIT 500 FOR UPDATE OF a SKIP LOCKED) RETURNING id)
        DELETE FROM outbox WHERE status='sent' AND topic='audit.write' AND payload->>'id' IN (SELECT id::text FROM expired)
    """), {"cutoff":stamp-timedelta(days=days("FMA_AUDIT_DAYS",180))})

    return True


def maintain():
    from finance_multiagent.infrastructure.events.logging import DIRECTORY, expire
    from finance_multiagent.infrastructure.persistence.session import session_factory
    from finance_multiagent.shared.clock import now

    # Hold the advisory transaction lock across the shared log directory scan too.
    with session_factory().begin() as session:
        stamp = now()
        if database(session, stamp):
            expire(DIRECTORY, stamp.date(), days("FMA_LOG_DAYS", 30))


def serve(stopping):
    import logging

    while not stopping.is_set():
        try:
            maintain()
        except Exception:
            logging.getLogger(__name__).exception("Periodic retention failed")
            stopping.wait(30)
        else:
            stopping.wait(300)
