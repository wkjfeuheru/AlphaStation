from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

import os
from sqlalchemy import URL

def database_url():
    return URL.create("postgresql+psycopg", username=os.environ["POSTGRES_USER"],
                      password=os.environ["POSTGRES_PASSWORD"], host="postgres",
                      database=os.environ["POSTGRES_DB"], query={"connect_timeout": "3"})


_factory = None


def session_factory() -> sessionmaker[Session]:
    global _factory
    if _factory is None:
        _factory = sessionmaker(create_engine(database_url(), pool_size=12, pool_pre_ping=True),
                                expire_on_commit=False)
    return _factory


def sessions() -> Iterator[Session]:
    with session_factory()() as session:
        yield session


def close():
    """Called after process work has drained, never from a transaction callback."""
    global _factory
    if _factory is not None:
        _factory.kw["bind"].dispose()
        _factory = None
