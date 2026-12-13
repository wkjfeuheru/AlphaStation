"""Check D7 against real constraints in a rolled-back QA database transaction."""
import os
from secrets import token_urlsafe
from types import SimpleNamespace
from uuid import uuid4
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from finance_multiagent.application.accounts.service import create_user
from finance_multiagent.application.api.planning import degrade
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.infrastructure.persistence.models.models import TaskRun
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.application.research import plans
from finance_multiagent.application.research import task_worker as plan_executor
from finance_multiagent.application.accounts.auth import actor_id
from finance_multiagent.shared.clock import now


def main():
    os.environ["FMA_AUTH_MODE"]="account"
    engine = session_factory().kw["bind"]
    with engine.connect() as conn, conn.begin() as outer:
        with Session(conn, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
            admin = create_user(db, "check-"+uuid4().hex+"@qa.local","验收管理员",token_urlsafe(24),"admin")
            actor_id.set(admin.id)
            workspace = db.scalars(select(Workspace).limit(1)).one()
            plan = plans.create(db, {"source":"workflow","template":"report_comment",
                "workspace_id":encode_id("ws",workspace.id),"mode_rationale":"验证审核降级",
                "inputs":{"ticker":"600519.SH","as_of":"2026-11-27"},"activated_optional_task_keys":["review"]})
            task = next(t for t in plans.task_rows(db,plan) if t.task_key=="review")
            run=TaskRun(id=new_uuid(),workspace_id=workspace.id,task_id=task.id,attempt=task.max_attempts,
                input_fingerprint="a"*64,status="running",started_at=now(),created_at=now())
            db.add(run)
            task.attempts,task.current_task_run_id=task.max_attempts,run.id
            db.flush()
            plan_executor.fail(db,plan,task,run,DomainError("upstream_unavailable","技术失败",retryable=True))
            assert task.last_error=="review_runtime_failed"
            plan.status,plan.waiting_reason="waiting","needs_attention"
            db.flush()
            args=(encode_id("pl",plan.id),encode_id("tk",task.id),SimpleNamespace(state=SimpleNamespace(request_id="qa")),{"reason":"技术重试已耗尽"},db)
            task.last_error="request_revision"
            db.flush()
            try:
                degrade(*args)
            except DomainError as e:
                assert e.code=="optional_task_degrade_denied"
            else:
                raise AssertionError("content-based review bypass")
            task.last_error="review_runtime_failed"
            db.flush()
            degrade(*args)
            assert plan.status=="running" and task.status=="CANCELLED"
            assert db.scalar(text("select count(*) from audit_logs where action='optional_task_degrade' and target_id=:id"),{"id":task.id})>=1
            assert next(t for t in plans.task_rows(db,plan) if t.task_key=="approval").status!="SUCCEEDED"
        outer.rollback()
    print("PASS D7 exhausted technical review, denied business revision, preserved approval and audit; rolled back")


if __name__=="__main__":
    main()
