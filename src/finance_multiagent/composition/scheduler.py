from finance_multiagent.composition.agents import initialize
initialize()
import logging
import signal
from pathlib import Path
from threading import Event

from sqlalchemy.exc import SQLAlchemyError

from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.application.automations.runs import dispatch_due

log = logging.getLogger(__name__)


def main():
    stopping = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.set())
    pulse = Path("/tmp/scheduler-ready")
    try:
        while not stopping.is_set():
            try:
                with session_factory()() as session:
                    count = dispatch_due(session)
                pulse.touch()
                stopping.wait(0.1 if count == 32 else 1)
            except (SQLAlchemyError, OSError, ValueError):
                pulse.unlink(missing_ok=True)
                log.exception("Automation scheduler database unavailable")
                stopping.wait(2)
    finally:
        pulse.unlink(missing_ok=True)
        from finance_multiagent.composition import close_services
        close_services()


if __name__ == "__main__":
    main()

