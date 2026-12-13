from finance_multiagent.application.provenance import queries as use_cases
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from finance_multiagent.application.api.deps import db_session

router = APIRouter(prefix="/api/v1")


@router.get("/provenance")
def listing(session: Session = Depends(db_session), turn_id: str | None = None, plan_id: str | None = None,
            task_run_id: str | None = None, source: str | None = None, status: str | None = None,
            cursor: str | None = None, limit: int | None = None):
    return use_cases.listing(session=session, turn_id=turn_id, plan_id=plan_id, task_run_id=task_run_id, source=source, status=status, cursor=cursor, limit=limit)


@router.get("/provenance/{provenance_id}")
def detail(provenance_id: str, session: Session = Depends(db_session)):
    return use_cases.detail(provenance_id=provenance_id, session=session)




