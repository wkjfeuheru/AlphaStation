"""Run-scoped references; only RunContext is persisted."""
from dataclasses import dataclass
from typing import Callable
from ..ports.resources import ArtifactArchive
from ..ports.governance import BudgetLedger, ToolInvoker
from ..ports.sandbox import SandboxBackend

@dataclass(frozen=True)
class RuntimeServices:
    tools: ToolInvoker
    sandbox: SandboxBackend
    artifacts: ArtifactArchive | None
    budget: BudgetLedger | None
    events: Callable
