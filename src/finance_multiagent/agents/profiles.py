"""Role configuration is separate from tool permissions and execution transport."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AgentProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    role: str
    depth: int = Field(ge=0, le=1)
    planning: Literal["off", "global", "local"]
    delegate: bool
    ptc: bool
    child_ptc: bool = False
    skills: bool = True
    memory: Literal["off", "read", "write"] = "read"
    tools: frozenset[str] = frozenset()
    child_budget: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def child_boundary(self):
        from ..harness.capabilities.budget.policy import validate_child_limits
        validate_child_limits(self.child_budget)
        if self.depth == 1 and (self.delegate or self.child_ptc or self.planning == "global"):
            raise ValueError("subagents cannot delegate or own the global plan")
        return self

    def to_dict(self):
        return self.model_dump(mode="json")

    @property
    def result_limits(self):
        """Host policy; not a new checkpoint or persisted role-profile field."""
        from ..harness.capabilities.subagent.results import ResultLimits
        if self.role in {"reviewer", "risk"}:
            return ResultLimits(model_bytes=32 * 1024, assembled_bytes=128 * 1024)
        return ResultLimits()


def main_profile(*, child_budget=None):
    from ..harness.capabilities.budget.policy import validate_child_limits
    return AgentProfile(role="main", depth=0, planning="global", delegate=True,
                        ptc=False, child_ptc=True, memory="write",
                        child_budget=validate_child_limits({} if child_budget is None else child_budget))


def child_profile(parent, *, role, tools):
    if parent.depth != 0 or not parent.delegate:
        raise PermissionError("role cannot delegate")
    return AgentProfile(role=role, depth=1, planning="local", delegate=False,
                        ptc=parent.child_ptc and "execute_code" in tools,
                        tools=frozenset(tools), memory="read" if parent.memory != "off" else "off")
