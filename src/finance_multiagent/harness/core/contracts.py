"""Serializable execution contracts; runtime services never enter agent state."""
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Literal, TYPE_CHECKING

if TYPE_CHECKING:
    from finance_multiagent.harness.runtime.context import RuntimeServices

from pydantic import BaseModel, ConfigDict, Field


@dataclass(frozen=True)
class RunContext:
    workspace_id: str
    user_id: str
    run_id: str
    namespace: str
    role: str
    parent_run_id: str | None = None
    task_id: str | None = None
    deadline: float | None = None
    allowed_tools: frozenset[str] = frozenset()
    denied_tools: frozenset[str] = frozenset()
    caller_mode: Literal["direct", "ptc"] = "direct"
    depth: int = 0
    policy_version: str = "1"


@dataclass(frozen=True)
class RuntimeContext:
    run: RunContext
    cancelled: Callable[[], bool] = lambda: False
    on_event: Callable | None = None
    services: "RuntimeServices | None" = None


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=128)
    arguments: dict = Field(default_factory=dict)
    logical_id: str | None = None


@dataclass(frozen=True)
class ModelRequest:
    messages: list[dict]
    tools: list[dict]
    system_prompt: str = ""
    response_schema: dict | None = None
    max_output_tokens: int = 4096
    attempt_id: str = ""
    capability_state: dict = field(default_factory=dict)
    fragments: tuple = ()

    def override(self, **changes):
        return replace(self, **changes)


class ModelResponse(BaseModel):
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: dict[str, int] | None = None
    finish_reason: str = "stop"
    structured: Any = None


class ToolResult(BaseModel):
    status: Literal["ok", "partial", "error", "unknown_outcome", "waiting"] = "ok"
    content: Any = None
    error: str | None = None
    wait_ref: str | None = None
    # Updates are capability-owned and validated by the engine before commit.
    state_delta: dict[str, dict] = Field(default_factory=dict)
    # Only host-authorized completion tools may nominate a final structured result.
    completion: dict | None = None


@dataclass(frozen=True)
class RunOutcome:
    status: str
    answer: str
    usage: dict[str, int]
    checkpoint_ref: str
    reason: str | None = None
    wait_ref: str | None = None
    structured: Any = None
