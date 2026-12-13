"""Coordinate deployment-wide research admission and check for unresolved work."""
import argparse
import json
import os

from sqlalchemy import text

from finance_multiagent.shared.errors import DomainError

_LOCK = 782512018
_TRANSITIONS = {
    "open": {"draining"},
    "draining": {"open", "sealed"},
    "sealed": {"draining"},
}
_WAITING = "p.execution_status = 'WAITING' OR (p.execution_status IS NULL AND p.status = 'waiting')"
_BLOCKERS = {
    "turns": ("turns", "status IN ('queued', 'running')"),
    "plans": ("plans", """
        execution_status IN ('PENDING','RUNNING','RECOVERING','CANCELLING')
        OR (execution_status IS NULL AND status IN ('planned','running'))
    """),
    "task_runs": ("task_runs", "status = 'running'"),
    "tool_invocations": ("tool_invocations", "status IN ('running','unknown')"),
    "core_tools": ("workspace_tool_calls", "status IN ('running','prepared')"),
    "sandboxes": ("sandbox_executions", "status IN ('queued','reserved','running','export_pending')"),
    "scheduled_runs": ("scheduling.task_runs", "status IN ('queued','running')"),
    "jobs": ("jobs", "status IN ('queued','running')"),
    "exports": ("result_exports", "status IN ('pending','running')"),
    "memory_writes": ("memory_write_jobs", "status IN ('pending','running')"),
    "cleanup": ("knowledge_cleanup_jobs", "state = 'pending'"),
    "outbox": ("outbox", "status = 'pending'"),
}


def enabled():
    return os.getenv("FMA_RELEASE_CONTROL") == "1"


def _state(session, *, exclusive=False):
    if exclusive:
        # Writers can already hold business rows before checking admission. Avoid queuing
        # an exclusive lock behind those writers and blocking later shared acquisitions.
        acquired = session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": _LOCK})
        if not acquired:
            raise DomainError("release_busy", "准入事务尚未结束，请重新检查并重试", retryable=True)
    else:
        session.execute(text("SELECT pg_advisory_xact_lock_shared(:key)"), {"key": _LOCK})
    return session.execute(text(
        "SELECT mode, version, changed_at FROM release_admission WHERE singleton"
    )).mappings().one()


def admits(mode, closed_at, accepted_at=None):
    return mode == "open" or (
        mode == "draining" and accepted_at is not None and accepted_at < closed_at
    )


def admits_new(session):
    return not enabled() or _state(session).mode == "open"


def permit_work(session, *, plan_id=None):
    if not enabled():
        return True
    if _state(session).mode == "sealed":
        return False
    return plan_id is None or not session.scalar(text(
        "SELECT EXISTS(SELECT 1 FROM release_research_holds WHERE plan_id = :id)"
    ), {"id": plan_id})


def require_admission(session, *, turn=None):
    if not enabled():
        return
    state = _state(session)
    accepted = turn.created_at if turn is not None and turn.status == "running" else None
    if not admits(state.mode, state.changed_at, accepted_at=accepted):
        raise DomainError("release_in_progress", "系统正在进行发布维护，暂未接受新研究", retryable=True)


def require_resumption(session, plan_id):
    if not permit_work(session, plan_id=plan_id):
        raise DomainError("release_in_progress", "请先确认发布期间保留的研究断点", retryable=True)


def _find(session, table, predicate):
    rows = session.execute(text(f"""
        SELECT id::text, count(*) OVER () FROM {table}
        WHERE {predicate} ORDER BY id LIMIT 100
    """)).all()
    return {"count": rows[0][1], "sample_ids": [row[0] for row in rows]} if rows else None


def inventory(session):
    blockers = {}
    for kind, (table, predicate) in _BLOCKERS.items():
        if items := _find(session, table, predicate):
            blockers[kind] = items
    held = session.execute(text(f"""
        SELECT p.id::text AS plan_id, p.plan_version, p.waiting_reason,
               r.id::text AS run_id, r.checkpoint_id IS NOT NULL AS has_checkpoint, p.active_ms,
               h.plan_id IS NOT NULL AS held, count(*) OVER () AS total
        FROM plans p LEFT JOIN plan_runs r ON r.id = p.current_plan_run_id
        LEFT JOIN release_research_holds h ON h.plan_id = p.id
        WHERE ({_WAITING}) OR h.plan_id IS NOT NULL ORDER BY p.id LIMIT 100
    """)).mappings().all()
    if not held:
        return blockers, None
    budget = session.execute(text("""
        SELECT plan_id::text, dimension, limit_amount - held - spent AS remaining,
               closure_reserve FROM budget_accounts
        WHERE plan_id::text = ANY(:ids) ORDER BY dimension
    """), {"ids": [row.plan_id for row in held]}).all()
    rows = {row.plan_id: {k: v for k, v in row.items() if k != "total"} for row in held}
    for ident, dimension, remaining, reserve in budget:
        rows[ident].setdefault("budget", {})[dimension] = {"remaining": remaining, "closure_reserve": reserve}
    return blockers, {"count": held[0].total, "sample": list(rows.values())}


def verify_transition(state, mode, expected_version, blockers):
    if state.version != expected_version:
        raise DomainError("stale_version", "发布准入状态版本已变更", {"current_version": state.version})
    if mode not in _TRANSITIONS[state.mode]:
        raise DomainError("state_conflict", "发布准入状态不能直接切换")
    if mode == "sealed" and any(blockers.values()):
        raise DomainError("state_conflict", "仍有在途执行或待核实调用", {"blockers": blockers})
    return True


def inspect(session, *, mode=None, expected_version=None):
    state = _state(session, exclusive=mode is not None)
    blockers, held = inventory(session)
    if mode is not None:
        verify_transition(state, mode, expected_version, blockers)
        if mode == "sealed":
            session.execute(text(f"""
                INSERT INTO release_research_holds (plan_id, held_at)
                SELECT p.id, clock_timestamp() FROM plans p WHERE {_WAITING}
                ON CONFLICT (plan_id) DO NOTHING
            """))
        state = session.execute(text("""
            UPDATE release_admission SET mode = :mode, version = version + 1,
                changed_at = clock_timestamp()
            WHERE singleton RETURNING mode, version, changed_at
        """), {"mode": mode}).mappings().one()
        if mode == "sealed" and held:
            for row in held["sample"]:
                row["held"] = True
    return {**state, "blockers": blockers, "held_research": held}


def release_research(session, plan_id, expected_version):
    state = _state(session, exclusive=True)
    if state.version != expected_version or state.mode != "open":
        raise DomainError("state_conflict", "研究续跑确认要求当前准入已开放且版本匹配")
    changed = session.execute(text("""
        DELETE FROM release_research_holds WHERE plan_id = :id
        AND NOT EXISTS (SELECT 1 FROM tool_invocations
                        WHERE plan_id = :id AND status IN ('running','unknown'))
        AND NOT EXISTS (SELECT 1 FROM workspace_tool_calls
                        WHERE state->>'plan_id' = :plan_text AND status IN ('running','prepared'))
    """), {"id": plan_id, "plan_text": str(plan_id)}).rowcount
    if not changed:
        raise DomainError("state_conflict", "研究没有待放行的断点，或仍有待核实调用")
    return {"plan_id": str(plan_id), "released": True}


def main():
    from uuid import UUID

    from finance_multiagent.infrastructure.persistence.session import session_factory

    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("inspect")
    change = actions.add_parser("set")
    change.add_argument("mode", choices=tuple(_TRANSITIONS))
    change.add_argument("--expected-version", type=int, required=True)
    release = actions.add_parser("release-research", help="remove a reconciled research hold after owner approval")
    release.add_argument("plan_id", type=UUID)
    release.add_argument("--expected-version", type=int, required=True)
    args = parser.parse_args()
    if not enabled():
        parser.error("FMA_RELEASE_CONTROL=1 must be explicitly enabled")
    try:
        with session_factory().begin() as session:
            if args.action == "release-research":
                result = release_research(session, args.plan_id, args.expected_version)
            else:
                result = inspect(session, mode=getattr(args, "mode", None),
                                 expected_version=getattr(args, "expected_version", None))
    except DomainError as error:
        parser.exit(2, json.dumps({"error": error.code, "detail": error.details}) + "\n")
    print(json.dumps(result, default=str))


if __name__ == "__main__":
    main()
