import logging
import signal
from pathlib import Path
from time import monotonic
from .runtime_logs import DIRECTORY, expire
from ..services import retention
from ..core.clock import now
from threading import Event

from sqlalchemy.exc import SQLAlchemyError

from finance_multiagent.db.session import session_factory
from finance_multiagent.services.automation_runs import dispatch_due

log = logging.getLogger(__name__)


def main():
    stopping = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.set())
    pulse = Path("/tmp/scheduler-ready")
    maintenance_at = 0
    try:
        while not stopping.is_set():
            try:
                with session_factory()() as session:
                    count = dispatch_due(session)
                if monotonic() >= maintenance_at:
                    with session_factory()() as session:
                        stamp = now()
                        retention.database(session, stamp)
                        session.commit()
                    expire(DIRECTORY, stamp.date(), retention.days("FMA_LOG_DAYS",30))
                    maintenance_at = monotonic() + 300
                pulse.touch()
                stopping.wait(0.1 if count == 32 else 1)
            except (SQLAlchemyError, OSError, ValueError):
                pulse.unlink(missing_ok=True)
                log.exception("Automation scheduler database unavailable")
                stopping.wait(2)
    finally:
        pulse.unlink(missing_ok=True)


if __name__ == "__main__":
    main()

