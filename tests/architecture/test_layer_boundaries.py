"""The four layers are enforced across both eager and deferred imports."""
import ast
import importlib.util
from pathlib import Path

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
PACKAGE = ROOT / "src/finance_multiagent"


def test_layers_do_not_import_upper_implementations():
    forbidden = {
        "shared": {"application", "agents", "harness", "infrastructure", "composition"},
        "agents": {"application", "infrastructure", "composition"},
        "harness": {"application", "infrastructure", "composition"},
        "infrastructure": {"application", "composition"},
        "application": {"composition"},
    }
    violations = []
    for path in PACKAGE.rglob("*.py"):
        relative = path.relative_to(PACKAGE)
        if "migrations" in relative.parts or "skills" in relative.parts:
            continue
        layer = relative.parts[0]
        module = ".".join(path.relative_to(ROOT / "src").with_suffix("").parts)
        package = module.removesuffix(".__init__") if path.name == "__init__.py" else module.rpartition(".")[0]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            targets = []
            if isinstance(node, ast.ImportFrom):
                targets = [importlib.util.resolve_name("." * node.level + (node.module or ""), package)
                           if node.level else node.module or ""]
            elif isinstance(node, ast.Import):
                targets = [name.name for name in node.names]
            for target in targets:
                if target.startswith("finance_multiagent."):
                    owner = target.split(".")[1]
                    if owner in forbidden.get(layer, set()):
                        violations.append(f"{relative}:{node.lineno} -> {target}")
                    if layer == "application" and "api" not in relative.parts and target.startswith("finance_multiagent.application.api"):
                        violations.append(f"{relative}:{node.lineno} -> HTTP adapter")
                if layer in {"harness", "agents", "shared"} and target.split(".")[0] in {"sqlalchemy", "redis", "openai", "minio", "httpx", "fastapi"}:
                    violations.append(f"{relative}:{node.lineno} -> provider {target}")
    assert not violations, "\n".join(violations)


def test_engine_and_tool_execution_have_single_owners():
    owners = {name: [] for name in ["AgentEngine", "ToolRegistry", "ToolDispatcher", "ToolGateway", "SandboxManager"]}
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.ClassDef) and node.name in owners:
                owners[node.name].append(str(path.relative_to(PACKAGE)))
    assert all(len(paths) == 1 for paths in owners.values()), owners


def test_old_packages_are_removed_except_frozen_migration_import():
    allowed = {"application", "agents", "harness", "infrastructure", "shared", "composition", "db", "__pycache__"}
    assert not [p.name for p in PACKAGE.iterdir() if p.is_dir() and p.name not in allowed]
    assert [p.name for p in (PACKAGE / "db").glob("*.py")] == ["workspace_names.py"]
