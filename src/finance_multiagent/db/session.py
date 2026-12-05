from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from ..core.infra import database_url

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
