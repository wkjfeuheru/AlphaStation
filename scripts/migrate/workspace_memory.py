"""Run inside the configured application image. Preview by default, no model calls."""

import argparse
from collections import Counter
from uuid import UUID

from sqlalchemy import select

from finance_multiagent.application.workspaces.memory_migration import migrate_one
from finance_multiagent.infrastructure.persistence.models.knowledge import MemoryHead
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", type=UUID, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--reextract",
        action="store_true",
        help="Schedule budgeted extraction and manual review of incomplete records",
    )
    args = parser.parse_args()
    factory = session_factory()
    with factory() as session:
        actor = session.get_one(Workspace, args.workspace).owner_id
        ids = list(
            session.scalars(
                select(MemoryHead.logical_id).where(
                    MemoryHead.workspace_id == args.workspace,
                    MemoryHead.schema_version < 2,
                    MemoryHead.deleted_at.is_(None),
                )
            )
        )
    counts = Counter()
    for logical in ids:
        with factory() as session:
            try:
                status = migrate_one(
                    session, args.workspace, actor, logical, apply=args.apply, reextract=args.reextract
                )
                if args.apply:
                    session.commit()
                counts[status] += 1
            except DomainError as error:
                counts["blocked"] += 1
                print(logical, error.code)
    print(dict(counts))
    if counts["blocked"] or counts["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
