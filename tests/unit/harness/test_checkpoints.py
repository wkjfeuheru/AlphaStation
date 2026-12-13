import asyncio
from importlib.util import find_spec

import pytest
from sqlalchemy import create_engine


def store_type():
    assert find_spec("finance_multiagent.infrastructure"), "checkpoint adapter is missing"
    from finance_multiagent.infrastructure.persistence.checkpoints import SqlCheckpointStore
    return SqlCheckpointStore


def test_checkpoint_survives_new_connection_and_rejects_stale_writer(tmp_path):
    Store = store_type()
    engine = create_engine("sqlite:///" + str(tmp_path / "checkpoints.db"))
    Store.create_schema(engine)
    store = Store(engine)
    state = {"revision": 0, "messages": [{"role": "user", "content": "hello"}]}
    assert asyncio.run(store.commit("w:r", state, 0)) == 1
    engine.dispose()
    replacement = Store(create_engine("sqlite:///" + str(tmp_path / "checkpoints.db")))
    assert asyncio.run(replacement.load("w:r"))["messages"][0]["content"] == "hello"
    with pytest.raises(ValueError, match="conflict"):
        asyncio.run(replacement.commit("w:r", state, 0))


def test_checkpoint_rejects_runtime_objects_before_writing(tmp_path):
    Store = store_type()
    engine = create_engine("sqlite:///" + str(tmp_path / "checkpoints.db"))
    Store.create_schema(engine)
    store = Store(engine)
    with pytest.raises(TypeError):
        asyncio.run(store.commit("w:r", {"client": object()}, 0))
    assert asyncio.run(store.load("w:r")) is None
