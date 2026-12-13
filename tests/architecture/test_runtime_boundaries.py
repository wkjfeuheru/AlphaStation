"""The shared factory and synchronous launcher must work without application adapters."""
import os
from pathlib import Path
import subprocess
import sys


def test_factory_and_launcher_do_not_load_application_or_providers():
    code = '''
import sys
from finance_multiagent.harness.factory import build_engine
from finance_multiagent.harness.runtime.launcher import launch
from finance_multiagent.harness.tools.adapter import CallableTool
from finance_multiagent.harness.tools.catalog import ToolCatalog
for prefix in ("finance_multiagent.agent", "finance_multiagent.application", "finance_multiagent.infrastructure",
               "finance_multiagent.db", "finance_multiagent.composition", "sqlalchemy", "openai", "minio"):
    assert not any(n == prefix or n.startswith(prefix + ".") for n in sys.modules), prefix
'''
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).parents[2] / "src"))
    result = subprocess.run([sys.executable, "-c", code], env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_application_runtime_requires_explicit_composition():
    code = '''
import sys
from finance_multiagent.application.runtime import dependencies
try:
    dependencies()
except RuntimeError as error:
    assert "configured" in str(error)
else:
    raise AssertionError("unconfigured application must not create providers")
assert "finance_multiagent.composition" not in sys.modules
assert "sqlalchemy" not in sys.modules
'''
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).parents[2] / "src"))
    result = subprocess.run([sys.executable, "-c", code], env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_launcher_revalidates_restored_checkpoint_before_reusing_answer():
    import pytest
    from finance_multiagent.harness.runtime.launcher import launch
    from finance_multiagent.harness.core.contracts import ModelResponse, RunContext, RuntimeContext
    from finance_multiagent.harness.factory import build_engine
    from support.native_fixtures import MemoryCheckpoints

    class Model:
        calls = 0

        async def complete(self, request, context):
            self.calls += 1
            return ModelResponse(content="saved answer", usage={"input_tokens": 2, "output_tokens": 3})

    model, store = Model(), MemoryCheckpoints()
    engine = build_engine(model=model, tools=[], gateway=None, checkpoints=store, prompt="")
    context = RuntimeContext(RunContext("w", "u", "r", "r", "main"))
    args = dict(engine=engine, store=store, context=context, checkpoint_thread="r", user_text="question",
                history=(), resume_checkpoint=False, inputs=lambda: [])
    assert launch(**args, check_restored=lambda _: None)[:2] == (
        "saved answer", {"prompt_tokens": 2, "completion_tokens": 3})

    def deny(_):
        raise PermissionError("revoked")

    from finance_multiagent.shared.errors import DomainError
    with pytest.raises(DomainError) as error:
        launch(**args, check_restored=deny)
    assert isinstance(error.value.__cause__, PermissionError)
    assert model.calls == 1
