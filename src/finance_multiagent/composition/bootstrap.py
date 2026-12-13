from finance_multiagent.composition.agents import initialize
initialize()
from alembic import command
from alembic.config import Config
from minio.versioningconfig import ENABLED, VersioningConfig
from sqlalchemy import create_engine, text

from finance_multiagent.shared.ids import LOCAL_USER_ID
from finance_multiagent.infrastructure.storage.objects import bucket_name
from finance_multiagent.infrastructure.persistence.session import database_url
from finance_multiagent.infrastructure.storage.objects import object_store


def seed_local_user():
    with create_engine(database_url()).begin() as connection:
        connection.execute(text("""
            INSERT INTO users (id, email, display_name, password_hash, role, status)
            VALUES (:id, 'local@alphastation.local', '本地用户', 'local', 'admin', 'active')
            ON CONFLICT (id) DO NOTHING
        """), {"id": str(LOCAL_USER_ID)})


def main():
    command.upgrade(Config("alembic.ini"), "head")
    seed_local_user()
    storage = object_store()
    bucket = bucket_name()
    if not storage.bucket_exists(bucket):
        storage.make_bucket(bucket)
    if storage.get_bucket_versioning(bucket).status != ENABLED:
        storage.set_bucket_versioning(bucket, VersioningConfig(ENABLED))
    from finance_multiagent.infrastructure.persistence.session import session_factory
    from finance_multiagent.application.research.skill_bundles import publish
    with session_factory()() as session:
        publish(session)
    print('{"event":"bootstrap.completed"}', flush=True)


if __name__ == "__main__":
    main()
