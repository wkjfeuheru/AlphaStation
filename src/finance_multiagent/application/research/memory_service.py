from finance_multiagent.harness.capabilities.memory.service import MemoryService as CachedMemoryService
"""Scoped adapter to the existing preference and semantic publication services."""
from uuid import UUID

from finance_multiagent.application.research import memory as research_memory
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.application.research.ownership import owned_scope


class MemoryService(CachedMemoryService):
    def __init__(self, owner):
        self.owner = dict(owner)
        super().__init__(self.resolve_scope, research_memory.recall_for_run, research_memory.refresh_recalled)

    def resolve_scope(self, context):
        if "memory_turn" in self.owner:
            return UUID(context.run.workspace_id), UUID(context.run.user_id), self.owner["query"], None
        with session_factory()() as session:
            plan, task, _, _ = owned_scope(session, self.owner)
            workspace, plan_id = plan.workspace_id, plan.id
            query = ((task.brief or {}).get("objective") if task else None) or plan.inputs.get("question", "")
        return workspace, UUID(context.run.user_id), query, plan_id
