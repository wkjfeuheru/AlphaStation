from fastapi import APIRouter
from pydantic import BaseModel

from finance_multiagent.shared.errors import DomainError

router = APIRouter(prefix="/api/v1")


class FolderPicker(BaseModel):
    initial_path: str | None = None


@router.post("/system/folder-picker")
def folder_picker(payload: FolderPicker | None = None):
    raise DomainError("unsupported_environment", "当前部署在容器中，无法唤起本机目录选择器")
