"""ASGI composition entry point and process resource lifecycle."""
import asyncio
import os
from contextlib import asynccontextmanager, ExitStack
from .agents import initialize

initialize()
from finance_multiagent.application.api.app import app

@asynccontextmanager
async def lifespan(_app):
    initialize()
    from finance_multiagent.infrastructure.persistence.session import session_factory
    from finance_multiagent.application.conversations.service import concurrency_limit

    def warm_database():
        # Hold each connection until the pool has room for the first eight simultaneous turns.
        with ExitStack() as connections:
            engine = session_factory().kw["bind"]
            for _ in range(min(8, concurrency_limit())):
                connections.enter_context(engine.connect())

    try:
        if os.getenv("POSTGRES_USER"):
            await asyncio.to_thread(warm_database)
        yield
    finally:
        from finance_multiagent.composition import close_services
        await asyncio.to_thread(close_services)


app.router.lifespan_context = lifespan
