"""Bounded delegation and wait tool contracts."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from finance_multiagent.harness.capabilities.permission.scope import Grant

class Dispatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role_id: str = Field(max_length=80)
    base_version: int = Field(ge=1, strict=True)
    task_key: str | None = Field(default=None, max_length=80)
    task_id: str | None = Field(default=None, max_length=80)
    goal: str | None = Field(default=None, min_length=1, max_length=2000)
    input_refs: list[str] = Field(default_factory=list, max_length=32)
    expected_outputs: list[Literal["summary", "artifact_refs", "missing", "checks"]] = Field(default_factory=lambda: ["summary"], max_length=4)
    task_grant: Grant | None = None


class Wait(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_ids: list[str] = Field(min_length=1, max_length=32)


