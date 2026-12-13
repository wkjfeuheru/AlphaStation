"""R1 foundations must be importable without executing application or vendor code."""
import ast
import importlib.util
import os
from pathlib import Path
import subprocess
import sys


def test_foundations_do_not_load_business_or_infrastructure():
    code = '''
import sys
from finance_multiagent.agents import profiles, roles, prompts, skill_catalog
from finance_multiagent.shared import errors, ids, clock, paging, paths, serialization
from finance_multiagent.harness.core import contracts
from finance_multiagent.harness.ports import sandbox, resources, execution, governance, models
for prefix in ("finance_multiagent.application", "finance_multiagent.runtime",
               "finance_multiagent.execution", "finance_multiagent.infrastructure",
               "finance_multiagent.agent", "finance_multiagent.data", "finance_multiagent.api",
               "finance_multiagent.composition", "sqlalchemy", "openai", "redis", "minio"):
    assert not any(n == prefix or n.startswith(prefix + ".") for n in sys.modules), prefix
'''
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).parents[2] / "src"))
    result = subprocess.run([sys.executable, "-c", code], text=True, capture_output=True, env=env)
    assert result.returncode == 0, result.stderr


def test_pure_profiles_take_explicit_budget_without_reading_environment(monkeypatch):
    import pytest
    from finance_multiagent.agents.profiles import main_profile
    monkeypatch.setenv("FMA_SUBAGENT_BUDGET_LIMITS", '{"tokens":"20"}')
    assert main_profile().child_budget == {}
    assert main_profile(child_budget={"tokens": "30"}).child_budget == {"tokens": "30"}
    with pytest.raises(ValueError):
        main_profile(child_budget=[])


def test_role_validation_uses_supplied_catalogs():
    import pytest
    from finance_multiagent.agents import roles
    from finance_multiagent.agents.skill_catalog import CATALOG
    from finance_multiagent.shared.errors import DomainError
    # With no externally registered tools, published finance grants must fail closed.
    with pytest.raises(DomainError):
        roles.catalog(remote_tools=frozenset(), skill_catalog=CATALOG)


def test_configured_profile_rejects_null_budget_configuration(monkeypatch):
    import pytest
    from finance_multiagent.composition.config import configured_main_profile
    monkeypatch.setenv("FMA_SUBAGENT_BUDGET_LIMITS", "null")
    with pytest.raises(ValueError, match="budget"):
        configured_main_profile()


def test_shared_has_no_hidden_business_or_vendor_imports():
    root = Path(__file__).parents[2] / "src/finance_multiagent/shared"
    assert root.is_dir()
    for path in root.glob("*.py"):
        package = "finance_multiagent.shared"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                name = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
                assert not name.startswith(("sqlalchemy", "fastapi"))
                assert not name.startswith("finance_multiagent.") or name.startswith("finance_multiagent.shared"), (path, name)
