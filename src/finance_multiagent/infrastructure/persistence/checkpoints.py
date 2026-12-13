"""Portable SQL CAS checkpoints; PostgreSQL is the production database."""
import asyncio
from copy import deepcopy
import json

from sqlalchemy import Column, Integer, JSON, MetaData, String, Table, insert, select, update, text
from sqlalchemy.exc import IntegrityError

metadata = MetaData()
checkpoints = Table("agent_checkpoints", metadata,
                    Column("namespace", String(512), primary_key=True),
                    Column("revision", Integer, nullable=False),
                    Column("state", JSON, nullable=False))


class SqlCheckpointStore:
    def __init__(self, engine, *, guard=None):
        self.engine, self.guard = engine, guard

    def scoped(self, guard):
        return type(self)(self.engine, guard=guard)

    @staticmethod
    def create_schema(engine):
        """Explicit bootstrap for standalone/isolated deployments, never per request."""
        metadata.create_all(engine)

    def get(self, config):
        """Read-only compatibility for committed chat history, never an executor."""
        from finance_multiagent.harness.core.messages import from_wire
        namespace = config["configurable"]["thread_id"]
        with self.engine.connect() as connection:
            state = connection.execute(select(checkpoints.c.state).where(
                checkpoints.c.namespace == namespace)).scalar_one_or_none()
        if state is None:
            return None
        return {"channel_values": {"messages": [from_wire(m) for m in state["messages"]]}}

    async def load(self, namespace):
        def read():
            with self.engine.connect() as connection:
                if self.guard:
                    self.guard(connection)
                row = connection.execute(select(checkpoints.c.state).where(
                    checkpoints.c.namespace == namespace)).scalar_one_or_none()
                if row is None and connection.dialect.name == "postgresql":
                    legacy = connection.scalar(text("SELECT to_regclass('langgraph.checkpoints')"))
                    if legacy and connection.scalar(text("SELECT EXISTS (SELECT 1 FROM langgraph.checkpoints "
                                                          "WHERE thread_id=:namespace)"), {"namespace": namespace}):
                        from finance_multiagent.shared.errors import DomainError
                        raise DomainError("checkpoint_migration_required", "旧引擎执行尚未排空；禁止从头重放工具")
                return deepcopy(row)
        return await asyncio.to_thread(read)

    async def commit(self, namespace, state, expected_revision):
        encoded = json.dumps(state, ensure_ascii=False, allow_nan=False)
        value = json.loads(encoded)
        value["revision"] = expected_revision + 1

        def write():
            try:
                with self.engine.begin() as connection:
                    if self.guard:
                        self.guard(connection)
                    if expected_revision == 0:
                        connection.execute(insert(checkpoints).values(namespace=namespace, revision=1, state=value))
                    else:
                        changed = connection.execute(update(checkpoints).where(
                            checkpoints.c.namespace == namespace, checkpoints.c.revision == expected_revision
                        ).values(revision=value["revision"], state=value))
                        if changed.rowcount != 1:
                            raise ValueError("checkpoint revision conflict")
            except IntegrityError as exc:
                raise ValueError("checkpoint revision conflict") from exc
            return value["revision"]
        return await asyncio.to_thread(write)
