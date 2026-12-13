import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from benchmarks.harness.ledger import ExperimentLedger
from finance_multiagent.harness.core.contracts import ModelRequest, ModelResponse


def runtime():
    assert importlib.util.find_spec('benchmarks.harness.runtime') is not None, 'runtime is not implemented'
    from benchmarks.harness import runtime
    return runtime


class Provider:
    def request_size(self, request):
        return 100

    async def complete(self, request, context):
        return ModelResponse(content='unmetered', usage=None)


def test_missing_provider_usage_stops_run_and_keeps_reservation(tmp_path):
    module = runtime()
    book = ExperimentLedger(tmp_path / 'db', cap='30', input_price='1', output_price='1')
    book.start('r', {})
    backend = module.MeteredModel(Provider(), book, 'r')
    with pytest.raises(module.ModelStopped):
        asyncio.run(backend.complete(ModelRequest(messages=[], tools=[]), SimpleNamespace()))
    assert book.spending()['unsettled'] == 1
    assert book.usage('r')['tokens'] is None


def test_live_preflight_refuses_production_database_without_connecting(monkeypatch):
    module = runtime()
    monkeypatch.setenv('POSTGRES_DB', 'finance')
    with pytest.raises(ValueError, match='isolated|隔离'):
        module.require_isolated_environment()


def test_live_price_file_requires_verified_positive_prices(tmp_path):
    module = runtime()
    with pytest.raises(ValueError):
        module.validate_prices({'model': 'm', 'input_cny_per_mtok': 0, 'output_cny_per_mtok': 1})
    with pytest.raises(ValueError):
        module.validate_prices({'model': 'm', 'input_cny_per_mtok': 1, 'output_cny_per_mtok': 1})


def test_physical_request_failure_charges_reported_usage_without_retries(tmp_path):
    module = runtime()
    class Failing(Provider):
        async def complete(self, request, context):
            error = ConnectionError('never persist provider text or credentials')
            error.usage = {'input_tokens': 20, 'output_tokens': 5}
            raise error
    book = ExperimentLedger(tmp_path / 'db', cap='30', input_price='1', output_price='1')
    book.start('r', {})
    with pytest.raises(module.ModelStopped):
        asyncio.run(module.MeteredModel(Failing(), book, 'r').complete(ModelRequest(messages=[], tools=[]), SimpleNamespace()))
    assert book.usage('r')['tokens'] == 25
    assert book.usage('r')['model_calls'] == 1
    assert book.spending()['unsettled'] == 0


@pytest.mark.parametrize('answer', ['{"n":NaN}', '{"n":Infinity}', '{"n":1e999}', '{"n":1,"n":2}'])
def test_final_answer_rejects_nonfinite_values_and_duplicate_keys(answer):
    with pytest.raises(ValueError):
        runtime().parse_answer(answer)


def test_final_answer_accepts_finite_json():
    assert runtime().parse_answer('{"value":1.25,"missing":null}') == {'value': 1.25, 'missing': None}
