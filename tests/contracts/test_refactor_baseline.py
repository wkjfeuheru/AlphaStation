"""Moving modules must not change published APIs, schemas or frozen resource identities."""
import json
from pathlib import Path

import pytest

from support.refactor_contracts import snapshot


@pytest.fixture(scope="module")
def contracts():
    expected = json.loads((Path(__file__).parents[1] / "fixtures/refactor-baseline.json").read_text(encoding="utf-8"))
    return expected, snapshot()


@pytest.mark.parametrize("key", ["openapi", "schemas", "tools", "roles", "packs", "prompts",
                               "run_context", "baseline", "digest"])
def test_published_contracts_unchanged(contracts, key):
    expected, actual = contracts
    assert actual[key] == expected[key]
