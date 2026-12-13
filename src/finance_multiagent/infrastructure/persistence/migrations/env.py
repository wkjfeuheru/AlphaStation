from alembic import context
from sqlalchemy import create_engine, text

from finance_multiagent.infrastructure.persistence.session import database_url

with create_engine(database_url()).begin() as connection:
    # Serialize migrations even when two operators run the initializer together.
    connection.execute(text("SELECT pg_advisory_xact_lock(782512001)"))
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
