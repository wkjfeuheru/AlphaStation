"""Concrete backend construction for the application agent service."""
from threading import Lock

_saver_lock = Lock()


def checkpointer():
    if getattr(checkpointer, "saver", None) is None:
        with _saver_lock:
            if getattr(checkpointer, "saver", None) is None:
                checkpointer.saver = open_checkpointer()
    return checkpointer.saver


def open_checkpointer():
    from finance_multiagent.infrastructure.persistence.session import session_factory
    from ..infrastructure.persistence.checkpoints import SqlCheckpointStore
    # Schema creation is handled by the application's Alembic migrations.
    return SqlCheckpointStore(session_factory().kw["bind"])




def program_runtime(owner):
    from ..harness.capabilities.ptc.runtime import ProgramRuntime
    from ..application.research.program_tools import ProgramTransactions
    from finance_multiagent.application.research.execution import REGISTRY
    return ProgramRuntime(ProgramTransactions(owner, REGISTRY))


def approvals(owner):
    from ..harness.capabilities.hitl.service import ApprovalService
    from ..infrastructure.persistence.approvals import ApprovalRepository
    from ..application.operations.tool_approvals import request_scope
    from finance_multiagent.application.research.root_state import emit
    return ApprovalService(ApprovalRepository(owner, scope=request_scope, emit=emit))


def initialize():
    from ..infrastructure.persistence.tool_receipts import configure as configure_receipts
    from ..application.research import root_state, branches
    from finance_multiagent.application.conversations.queue import guard_write
    configure_receipts(root_state.emit)
    from ..infrastructure.persistence.program_queue import configure as configure_queue
    from finance_multiagent.application.workspaces.cleanup import enqueue
    configure_queue(emit=root_state.emit, cleanup=enqueue)
    from ..infrastructure.events.tracing import initialize as initialize_tracing
    initialize_tracing()
    from ..infrastructure.events.outbox import configure as configure_outbox
    from ..application.events import deliver
    from finance_multiagent.application.operations.release import permit_work
    configure_outbox(deliver, permit_work)
    from ..application.runtime import AgentDependencies, configure
    from ..infrastructure.persistence.leases import checkpoint_guard
    from finance_multiagent.application.research.invocations import ExistingInvocationService
    from finance_multiagent.application.research.memory_service import MemoryService
    from . import models, resources
    from .config import configured_main_profile
    configure(AgentDependencies(model=models.chat_model, tiers=models.tiers, require_tier=models.require_tier,
        checkpoints=checkpointer, checkpoint_guard=lambda budget, namespace, stopped: checkpoint_guard(
            budget, namespace, stopped, task_guard=branches.guard, root_guard=root_state.guard, turn_guard=guard_write),
        program_runtime=program_runtime,
        approvals=approvals, invocations=ExistingInvocationService, memory=MemoryService,
        runtime_services=resources.runtime_services, main_profile=configured_main_profile,
        mcp_client=resources.mcp_client_factory, sandbox=resources.sandbox_manager, shell=resources.shell_runtime,
        model_budget_store=resources.model_budget_store))
