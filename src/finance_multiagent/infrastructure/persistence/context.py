"""Idempotent context snapshots written in the application's fenced transaction."""
from sqlalchemy.dialects.postgresql import insert
from finance_multiagent.infrastructure.persistence.models.knowledge import ContextSnapshot
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.serialization import digest

def record_snapshot(session, plan, run, child, payload, status):
    pinned = {
        "task_version":payload.get("task_version"), "plan_version":payload.get("plan_version"),
        "scope":payload.get("authorization"),"unsettled":payload["unsettled"],
        "research_contract":payload.get("research_contract"),
        "evidence":payload.get("root_evidence",[]),
        "task_statuses":[{"id":row["id"],"status":row["status"],"version":row["version"]}
                         for row in payload.get("tasks",[])],
    }
    session.execute(insert(ContextSnapshot).values(id=new_uuid(), workspace_id=plan.workspace_id,
            plan_id=plan.id, run_kind="task" if child else "plan", run_id=run.id,
            state_hash=digest(payload), payload=pinned, status=status, created_at=now()).on_conflict_do_nothing())

