"""Operational alerts follow the same retired catalog as connector discovery."""
import os
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from finance_multiagent.application.operations import monitor
from finance_multiagent.application.sources.iwencai import RETIRED_SOURCES


@pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated database required")
def test_unavailable_sources_excludes_retired_and_disabled(factory, monkeypatch):
    monkeypatch.setattr(monitor.shutil, "disk_usage", lambda _: SimpleNamespace(total=100, used=10))
    with factory() as session:
        session.execute(text("CREATE TEMP TABLE connectors(name text, enabled boolean, status text) ON COMMIT DROP"))
        session.execute(text("INSERT INTO connectors VALUES (:name, true, 'down')"),
                        [{"name": name} for name in RETIRED_SOURCES])
        session.execute(text("INSERT INTO connectors VALUES ('iwencai', true, 'ok'), ('other', false, 'down')"))
        assert monitor.snapshot(session)["unavailable_sources"] == 0
        session.execute(text("UPDATE connectors SET status='offline' WHERE name='iwencai'"))
        assert monitor.snapshot(session)["unavailable_sources"] == 1
