"""Batch reads retain catalog results with a constant number of database queries."""
import os

import pytest
from sqlalchemy import event, select

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated database required")


def test_skill_cards_keep_versions_order_and_use_bounded_queries(factory):
    from finance_multiagent.application.api.skills import card
    from finance_multiagent.application.api.skills import cards
    from finance_multiagent.infrastructure.persistence.models.orchestration import Bundle
    from finance_multiagent.infrastructure.persistence.models.orchestration import Skill
    from finance_multiagent.application.research import skill_bundles as skills
    from finance_multiagent.application.conversations.runner import skill_cards

    with factory() as session:
        skills.publish(session)
        rows = list(session.scalars(select(Skill).where(Skill.status == "enabled").order_by(Skill.name)))
        assert len(rows) > 1
        expected = [card(row, session.get(Bundle, row.current_bundle_id)) for row in rows]
        queries = []
        connection = session.connection()

        def record(conn, cursor, statement, parameters, context, many):
            queries.append(statement)

        event.listen(connection, "before_cursor_execute", record)
        try:
            assert cards(session, rows) == expected
            assert len(queries) == 1
            queries.clear()
            assert skill_cards(session) == [{"name": row["name"], "version": row["version"]} for row in expected]
            assert len(queries) == 1
            queries.clear()
            assert cards(session, []) == []
            assert not queries
        finally:
            event.remove(connection, "before_cursor_execute", record)
