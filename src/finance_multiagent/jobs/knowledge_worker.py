"""Retry memory publication and reconcile authorized data expiry off the turn worker."""
import logging

from finance_multiagent.db.session import session_factory
from ..knowledge import knowledge_cleanup, research_memory

log = logging.getLogger(__name__)


def serve(stopping):
    while not stopping.wait(2):
        try:
            with session_factory()() as session:
                knowledge_cleanup.schedule_expired(session)
            knowledge_cleanup.process_one()
            research_memory.process_one()
        except Exception as exc:
            log.warning("Knowledge worker could not reconcile a job (%s)", type(exc).__name__)
