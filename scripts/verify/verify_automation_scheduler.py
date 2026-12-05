"""Run with an isolated migrated DATABASE_URL and Redis. No external feed is called."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select, update

from finance_multiagent.db.models import Workspace
from finance_multiagent.db.session import session_factory
from finance_multiagent.core.ids import LOCAL_USER_ID, encode_id, new_uuid
from finance_multiagent.core.clock import now


def main():
    from finance_multiagent.db.automation import Automation, AutomationJob
    from finance_multiagent.automation import automation_runs as runs
    from finance_multiagent.automation import automations
    from finance_multiagent.governance.notifications import Notification

    factory = session_factory()
    with factory() as db:
        workspace = db.scalar(select(Workspace).where(Workspace.owner_id == LOCAL_USER_ID, Workspace.status == "active"))
        assert workspace, "create an isolated local workspace first"
        stamp = now().replace(second=0, microsecond=0)
        row = Automation(id=new_uuid(), workspace_id=workspace.id, owner_id=workspace.owner_id,
                         name="并发验收", kind="daily_news", status="active",
                         timezone="UTC", schedule_cron="* * * * *", rule={}, instructions="",
                         version=1, state={}, next_run_at=stamp-timedelta(minutes=8),
                         created_at=stamp, updated_at=stamp)
        db.add(row)
        db.commit()
        parent = row.id
        public = encode_id("au", parent)

    def tick():
        with factory() as db:
            return runs.dispatch_due(db, stamp)

    def claim(job):
        with factory() as db:
            return runs.claim(db, job, uuid4())

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: tick(), range(2)))
    with factory() as db:
        job, = db.scalars(select(AutomationJob).where(AutomationJob.automation_id == parent))
        assert job.scheduled_at == stamp and job.status == "queued"
        job_id = job.id
    with ThreadPoolExecutor(2) as pool:
        claims = list(pool.map(claim, [job_id, job_id]))
    assert sum(item is not None for item in claims) == 1
    first = next(item for item in claims if item)
    with factory() as db:
        # A stale holder cannot commit after takeover.
        db.execute(update(AutomationJob).where(AutomationJob.id == job_id).values(lease_expires_at=now()-timedelta(seconds=1)))
        db.commit()
    second = claim(job_id)
    assert second and second.token != first.token
    result = {"title": "收盘验收", "body": "行情已核对", "sources": []}
    with factory() as db:
        assert not runs.finish(db, first, result, {}, True)
        assert runs.finish(db, second, result, {"seen": ["news1"]}, True)
        assert not runs.finish(db, second, result, {}, True)
        notices = list(db.scalars(select(Notification).where(Notification.href.contains(encode_id("job", job_id)))))
        assert len(notices) == 1
        assert db.get(Automation, parent).state["value"] == {"seen": ["news1"]}
    with factory() as db:
        runs.dispatch_due(db, stamp+timedelta(minutes=5))
        pending = db.scalar(select(AutomationJob).where(AutomationJob.automation_id==parent, AutomationJob.status=="queued"))
        assert pending.scheduled_at == stamp + timedelta(minutes=5)
        # Editing a rule away and back invalidates the old monitoring state.
        old_config_lease = claim(pending.id)
        row = db.get(Automation, parent)
        row.state = {"revision": 3, "value": {}}
        db.commit()
        assert runs.finish(db, old_config_lease, result, {"stale": True}, False)
        assert db.get(Automation, parent).state == {"revision": 3, "value": {}}
        runs.dispatch_due(db, stamp+timedelta(minutes=6))
        pending_id = db.scalar(select(AutomationJob.id).where(AutomationJob.automation_id==parent, AutomationJob.status=="queued"))
        automations.remove(db, public, "1")
    assert claim(pending_id) is None
    with factory() as db:
        assert db.get(AutomationJob, pending_id).status == "cancelled"
        assert automations.get_run(db, public, encode_id("job", job_id))["result"] == result
    print("PASS coalescing, duplicate triggers, concurrent claims, lease takeover, fenced completion, notification deduplication, deletion and historical result")


if __name__ == "__main__":
    main()

