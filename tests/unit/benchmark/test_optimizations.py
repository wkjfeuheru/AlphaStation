"""Regression cases taken from the first frozen-data experiment."""
from copy import deepcopy

from jsonschema import Draft202012Validator
import pytest

from benchmarks.harness import tasks
from benchmarks.harness.evaluation import expected
from unit.benchmark.test_harness_benchmark import sample


def test_output_contract_accepts_gold_but_rejects_missing_metrics_and_wrong_period():
    for task in tasks.catalog():
        schema = tasks.answer_schema(task)
        validator = Draft202012Validator(schema)
        answer = expected(sample(), [task])[task['id']]
        validator.validate(answer)
        bad = deepcopy(answer)
        bad['rows'][0]['metrics'].pop(task['metrics'][0])
        assert list(validator.iter_errors(bad))
        bad = deepcopy(answer)
        bad['rows'][0]['period'] = 'wrong-period'
        assert list(validator.iter_errors(bad))


@pytest.mark.parametrize('mode', ['direct', 'ptc'])
def test_prompt_names_both_tools_without_search_guessing(mode):
    value = tasks.prompt(tasks.catalog()[0], mode, '2026-12-09')
    assert 'snapshot_read' in value and 'calculate' in value
    assert '__harness_result' in value
    assert 'fields' in value and 'financials' in value


def test_snapshot_contract_rejects_nonfinancial_fields_before_execution():
    from benchmarks.harness.tools import READ_SCHEMA
    validator = Draft202012Validator(READ_SCHEMA)
    for dataset in ('market', 'prices'):
        assert list(validator.iter_errors({'symbol': '600519.SH', 'dataset': dataset, 'fields': ['close']}))
        validator.validate({'symbol': '600519.SH', 'dataset': dataset})
    validator.validate({'symbol': '600519.SH', 'dataset': 'financials', 'fields': ['revenue']})
    assert list(validator.iter_errors({'symbol': '600519.SH', 'dataset': 'financials', 'fields': ['close']}))


def test_ptc_prompt_encourages_single_program_local_calculation_and_bounded_map():
    value = tasks.prompt(tasks.catalog()[5], 'ptc', '2026-12-09')
    assert 'mapLimit' in value and 'function({tools' in value
    assert '重复读取' in value and '本地' in value


def test_unknown_retry_keeps_token_reservation_and_requires_explicit_policy(tmp_path):
    from benchmarks.harness.ledger import ExperimentLedger, BudgetStop
    book = ExperimentLedger(tmp_path / 'db', cap=None, input_price=None, output_price=None)
    book.start('r', {})
    book.reserve('r', 'a', 70000, 4096)
    book.unknown('a')
    with pytest.raises(BudgetStop):
        book.reserve('r', 'b', 50000, 4096, allow_unknown_retry=True)
    book.reserve('r', 'c', 10000, 4096, allow_unknown_retry=True)
    book.settle('c', {'input_tokens': 1000, 'output_tokens': 100}, 1)
    assert book.usage('r')['tokens'] is None
    assert book.usage('r')['known_tokens'] == 1100


def test_metered_failure_preserves_safe_transport_diagnostics(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from benchmarks.harness.ledger import ExperimentLedger
    from benchmarks.harness.runtime import MeteredModel, ModelStopped
    from finance_multiagent.harness.core.contracts import ModelRequest
    class Backend:
        def request_size(self, request): return 100
        async def complete(self, request, context):
            exc = RuntimeError('SECRET HEADER CONTENT')
            exc.status_code = 503
            exc.request_id = 'req-123'
            raise exc
    book = ExperimentLedger(tmp_path / 'db', cap=None, input_price=None, output_price=None)
    book.start('r', {})
    with pytest.raises(ModelStopped) as caught:
        asyncio.run(MeteredModel(Backend(), book, 'r').complete(ModelRequest(messages=[], tools=[]), SimpleNamespace()))
    assert caught.value.retryable
    assert caught.value.status_code == 503
    with book.transaction() as db:
        import json
        events = [json.loads(row[0]) for row in db.execute('SELECT value FROM events')]
    failed = next(e for e in events if e['type'] == 'model.failed')
    assert failed['status_code'] == 503 and failed['request_id'] == 'req-123'
    assert 'SECRET' not in str(events)


def test_history_projection_preserves_results_latest_code_and_checkpoint_input():
    from finance_multiagent.harness.core.contracts import ModelRequest
    from benchmarks.harness.runtime import project_request
    messages = [
        {'role': 'assistant', 'tool_calls': [{'id': 'a', 'name': 'execute_code', 'arguments': {'code': 'old long code' * 100}}]},
        {'role': 'tool', 'tool_call_id': 'a', 'content': '{"summary":"evidence1"}'},
        {'role': 'assistant', 'tool_calls': [{'id': 'b', 'name': 'execute_code', 'arguments': {'code': 'latest code'}}]},
        {'role': 'tool', 'tool_call_id': 'b', 'content': '{"error":"fix me"}'},
    ]
    original = deepcopy(messages)
    result = project_request(ModelRequest(messages=messages, tools=[]))
    assert messages == original
    assert result.messages[0]['tool_calls'][0]['arguments']['code'] != 'old long code' * 100
    assert result.messages[1:] == messages[1:]


@pytest.mark.parametrize('status,category', [(401, 'model_access_denied'), (403, 'model_access_denied'),
                                           (400, 'model_request_invalid'), (404, 'model_request_invalid')])
def test_access_or_request_rejection_stops_batch(status, category):
    from types import SimpleNamespace
    from benchmarks.harness.runtime import model_failure_category, stops_batch
    assert model_failure_category(SimpleNamespace(status_code=status)) == category
    assert stops_batch({'failure': category}, {'model_calls': 1})
    assert not stops_batch({'failure': 'model_output_length_limit'}, {'model_calls': 1})

