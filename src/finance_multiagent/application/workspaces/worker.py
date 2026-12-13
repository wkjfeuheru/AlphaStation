"""Retry memory publication and reconcile authorized data expiry off the turn worker."""
import logging

from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.application.workspaces import knowledge_cleanup
from finance_multiagent.application.research import memory as research_memory

log = logging.getLogger(__name__)


def serve(stopping):
    while not stopping.wait(2):
        try:
            with session_factory()() as session:
                knowledge_cleanup.schedule_expired(session)
            knowledge_cleanup.process_one()
            research_memory.process_one()
            from finance_multiagent.application.workspaces.memory_worker import tick
            tick()
        except Exception as exc:
            log.warning("Knowledge worker could not reconcile a job (%s)", type(exc).__name__)
