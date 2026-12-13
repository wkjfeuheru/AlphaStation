"""Behavioral tests: financial truth, honest aggregation and durable spending limits."""
from copy import deepcopy
from decimal import Decimal
import importlib.util
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))


def api():
    assert importlib.util.find_spec('benchmarks') is not None, 'benchmark package has not been implemented'
    from benchmarks.harness import dataset, evaluation, ledger, tasks, tools
    return dataset, evaluation, ledger, tasks, tools


def test_sdk_constraints_follow_instructions_not_task_ids():
    from benchmarks.harness.tasks import prompt, catalog
    tasks = catalog(price_days=40)
    def render(task,mode='ptc'):
        return prompt(task,mode,'2026-12-12',program_completion=True,research_sdk=True)
    assert 'Math.abs' in render(tasks[5]) and '40个' in render(tasks[5])
    assert 'indexOf' in render(tasks[4]) and 'rank_change=' in render(tasks[4])
    assert '0.5' in render(tasks[1]) and '严格' in render(tasks[1])
    assert '>=1' in render(tasks[2]) and 'not_applicable' in render(tasks[2])
    assert 'Math.abs' not in render(dict(tasks[5],instruction='按价格升序。'))
    for task in tasks:
        assert task['instruction'] in render(task)
        assert render(task,'direct') == prompt(task,'direct','2026-12-12')


def sample():
    symbols = ['600519.SH', '000858.SZ', '000568.SZ', '600809.SH', '002304.SZ', '000596.SZ', '603369.SH', '600779.SH']
    return {
        'schema_version': 1, 'kind': 'synthetic_test_only', 'as_of': '2026-12-09',
        'adjustment': 'qfq', 'currency': 'CNY', 'amount_unit': 'yuan',
        'symbols': symbols,
        'records': {symbol: {
            'financials': {str(y): {'revenue': v, 'net_profit': 10, 'operating_cashflow': 12,
                                  'assets': 100, 'liabilities': 40}
                           for y, v in [(2023, 100), (2024, 110), (2025, 121)]},
            'market': {'date': '2025-12-04', 'close': 10, 'market_cap': 200},
            'prices': [{'date': f'2025-{10 + i // 28:02d}-{i % 28 + 1:02d}', 'close': 100 + i} for i in range(60)],
            'source_refs': ['raw:one'],
        } for symbol in symbols},
        'sources': {'raw:one': {'provider': 'test', 'fetched_at': '2026-12-10T00:00:00+00:00',
                                'tool': 'fixture', 'arguments': {}, 'raw': {'fixture': True}}},
    }


def test_oracle_growth_and_risk_are_independent_hand_checked_values():
    _, evaluation, _, tasks, _ = api()
    answers = evaluation.expected(sample(), tasks.catalog())
    row = answers['T1']['rows'][0]
    assert row['metrics'] == pytest.approx({'yoy_2024': .1, 'yoy_2025': .1, 'cagr': .1})
    assert answers['T6']['rows'][0]['metrics']['return'] == pytest.approx(.59)
    assert answers['T6']['rows'][0]['metrics']['max_drawdown'] == 0
    assert answers['T3']['selected'] == sorted(sample()['symbols'])
    assert answers['T4']['summary']['median_pe'] == 20


def test_frozen_tool_output_contracts_match_actual_results():
    from benchmarks.harness.tools import SnapshotTools, calculate
    from jsonschema import Draft202012Validator
    tools = SnapshotTools(sample(), None, '')
    specs = {s.name: s for s in tools.specs()}
    assert all(s.output_schema for s in specs.values())
    for dataset in ['financials', 'market', 'prices']:
        value = tools.read({'symbol': sample()['symbols'][0], 'dataset': dataset})
        Draft202012Validator(specs['snapshot_read'].output_schema).validate(value)
    for operation, values in [('ratio', [1, 4]), ('ratio', [1, 0]), ('median', [1, 3, 5]),
                              ('scenario', [100, 10]), ('growth', [100, 110, 121]), ('risk', [100, 110, 105])]:
        Draft202012Validator(specs['calculate'].output_schema).validate(calculate({'operation': operation, 'values': values}))
    assert 'value' in specs['calculate'].description


def test_completed_status_does_not_turn_wrong_or_unread_answer_into_success():
    _, evaluation, _, tasks, _ = api()
    task = tasks.catalog()[0]
    truth = evaluation.expected(sample(), [task])['T1']
    wrong = deepcopy(truth)
    wrong['rows'][0]['metrics']['cagr'] = 999
    assert not evaluation.grade(task, wrong, truth, {'raw:one'})['success']
    assert not evaluation.grade(task, truth, truth, set())['success']
    assert evaluation.grade(task, truth, truth, {'raw:one'})['success']


@pytest.mark.parametrize('mutate', [
    lambda x: x['rows'].append(deepcopy(x['rows'][0])),
    lambda x: x['rows'][0]['metrics'].update(cagr=float('nan')),
    lambda x: x.update(ranking=list(reversed(x['ranking']))),
    lambda x: x['rows'][0].update(period='2020'),
    lambda x: x['rows'][0].update(missing=['fabricated']),
])
def test_grader_rejects_duplicate_nan_wrong_order_period_or_missing(mutate):
    _, evaluation, _, tasks, _ = api()
    task = tasks.catalog()[0]
    truth = evaluation.expected(sample(), [task])['T1']
    answer = deepcopy(truth)
    mutate(answer)
    assert not evaluation.grade(task, answer, truth, {'raw:one'})['success']


def test_dataset_tampering_and_fake_live_data_fail_closed(tmp_path):
    dataset, _, _, _, _ = api()
    with pytest.raises(ValueError, match='real|真实|synthetic'):
        dataset.freeze(sample(), tmp_path / 'live')
    dataset.freeze(sample(), tmp_path / 'offline', allow_synthetic=True)
    path = tmp_path / 'offline' / 'snapshot.json'
    value = json.loads(path.read_text(encoding='utf-8'))
    value['records']['600519.SH']['market']['close'] = 999
    path.write_text(json.dumps(value), encoding='utf-8')
    with pytest.raises(ValueError, match='hash|哈希|integrity'):
        dataset.load(tmp_path / 'offline')


def test_real_snapshot_requires_raw_cell_bindings_not_a_real_label(tmp_path):
    dataset, _, _, _, _ = api()
    value = sample()
    value['kind'] = 'real_frozen'
    with pytest.raises(ValueError, match='binding|绑定|来源'):
        dataset.freeze(value, tmp_path / 'invalid')


def test_runtime_calculator_matches_hand_values_and_invalid_denominator():
    *_, tools = api()
    assert tools.calculate({'operation': 'growth', 'values': [100, 110, 121]})['cagr'] == pytest.approx(.1)
    assert tools.calculate({'operation': 'risk', 'values': [100, 80, 100]})['max_drawdown'] == pytest.approx(-.2)
    assert tools.calculate({'operation': 'ratio', 'values': [10, 0]})['value'] is None


def test_budget_reservation_survives_restart_and_unknown_blocks_new_calls(tmp_path):
    _, _, ledger, _, _ = api()
    db = tmp_path / 'experiment.sqlite'
    book = ledger.ExperimentLedger(db, cap='0.03', input_price='10', output_price='20')
    book.start('T1:1:direct', {'task': 'T1', 'repeat': 1, 'mode': 'direct'})
    book.reserve('T1:1:direct', 'call1', 1000, 1000)
    reopened = ledger.ExperimentLedger(db, cap='0.03', input_price='10', output_price='20')
    with pytest.raises(ledger.BudgetStop):
        reopened.reserve('T1:1:direct', 'call2', 1, 1)
    reopened.unknown('call1')
    with pytest.raises(ledger.BudgetStop, match='unknown|unsettled'):
        reopened.reserve('T1:1:direct', 'call3', 1, 1)
    assert reopened.spending()['held_cny'] == Decimal('0.03')


def test_failed_requests_with_usage_are_charged_and_zero_prices_rejected(tmp_path):
    _, _, ledger, _, _ = api()
    with pytest.raises(ValueError):
        ledger.ExperimentLedger(tmp_path / 'bad.sqlite', cap='30', input_price='0', output_price='0')
    book = ledger.ExperimentLedger(tmp_path / 'ok.sqlite', cap='30', input_price='10', output_price='20')
    book.start('r', {})
    book.reserve('r', 'a', 1000, 1000)
    book.settle('a', {'input_tokens': 100, 'output_tokens': 50}, 123, error='model_api_error')
    assert book.spending()['spent_cny'] == Decimal('0.002')
    assert book.usage('r')['tokens'] == 150
    assert book.usage('r')['model_calls'] == 1


@pytest.mark.parametrize('repeats', [1, 3])
def test_schedule_is_balanced_and_completed_run_cannot_be_restarted(tmp_path, repeats):
    _, _, ledger, tasks, _ = api()
    schedule = tasks.schedule(repeats)
    assert len(schedule) == 12 * repeats
    assert sum(x['mode'] == 'direct' for x in schedule[::2]) == 3 * repeats
    assert len({x['run_id'] for x in schedule}) == 12 * repeats
    for first, second in zip(schedule[::2], schedule[1::2]):
        assert first['task'] == second['task'] and first['repeat'] == second['repeat']
        assert {first['mode'],second['mode']} == {'direct','ptc'}
    book = ledger.ExperimentLedger(tmp_path / 'db', cap='30', input_price='1', output_price='1')
    assert book.start('r', {})
    book.finish('r', {'success': False, 'failure': 'answer_incorrect'})
    assert not book.start('r', {})


def test_report_uses_frozen_schedule_for_complete_and_interrupted_runs(tmp_path):
    from benchmarks.harness import report, tasks, ledger
    assert len(tasks.schedule()) == 12
    for repeats in (1,3):
        folder = tmp_path / str(repeats)
        book = ledger.ExperimentLedger(folder / 'experiment.sqlite', cap=None,input_price=None,output_price=None)
        schedule = tasks.schedule(repeats)
        book.bind({'schedule':schedule})
        for item in schedule:
            book.start(item['run_id'],item)
            book.finish(item['run_id'], {'success':True,'elapsed_ms':100})
            if item == schedule[-2]:
                early = report.generate(folder)
                assert not early['complete'] and early['not_started'] == 1
        final = report.generate(folder)
        assert final['complete'] and final['planned'] == 12 * repeats and final['not_started'] == 0


def test_report_counts_failures_unknown_usage_and_successful_pairs_only():
    _, evaluation, _, _, _ = api()
    rows = [
        {'task': 'T1', 'repeat': 1, 'mode': 'direct', 'success': True, 'tokens': 100, 'elapsed_ms': 2000},
        {'task': 'T1', 'repeat': 1, 'mode': 'ptc', 'success': True, 'tokens': 60, 'elapsed_ms': 1000},
        {'task': 'T2', 'repeat': 1, 'mode': 'direct', 'success': False, 'tokens': None, 'known_tokens': 25, 'elapsed_ms': 3000, 'failure': 'model_api_error'},
        {'task': 'T2', 'repeat': 1, 'mode': 'ptc', 'success': True, 'tokens': 30, 'elapsed_ms': 500},
    ]
    report = evaluation.summarize(rows)
    assert report['groups']['direct']['success_rate'] == .5
    assert report['groups']['direct']['unknown_usage_runs'] == 1
    assert report['groups']['direct']['known_tokens_total'] == 125
    assert report['paired_success']['count'] == 1
    assert report['paired_success']['mean_tokens_saved'] == 40
    assert report['paired_success']['mean_ms_saved'] == 1000


def test_t3_correct_numbers_without_conditional_reads_do_not_pass():
    _, evaluation, _, tasks, _ = api()
    assert hasattr(evaluation, 'execution_errors'), 'conditional data-access grading missing'
    task = tasks.catalog()[2]
    assert evaluation.execution_errors(task, sample(), [{'symbol': '600519.SH', 'dataset': 'financials'}])
    reads = []
    for symbol in task['symbols']:
        reads.extend([{'symbol': symbol, 'dataset': 'financials', 'fields': ['revenue']},
                      {'symbol': symbol, 'dataset': 'financials', 'fields': ['net_profit', 'operating_cashflow']}])
    assert evaluation.execution_errors(task, sample(), reads) == []


def test_evidence_requires_all_sources_supporting_a_metric():
    _, evaluation, _, tasks, _ = api()
    task = tasks.catalog()[0]
    truth = evaluation.expected(sample(), [task])['T1']
    for row in truth['rows']:
        row['source_refs'] = ['raw:2023', 'raw:2024', 'raw:2025']
    incomplete = deepcopy(truth)
    incomplete['rows'][0]['source_refs'] = ['raw:2025']
    assert not evaluation.grade(task, incomplete, truth, {'raw:2023', 'raw:2024', 'raw:2025'})['success']


def test_ptc_arm_cannot_call_business_tools_outside_program(tmp_path):
    _, _, ledger, _, tools = api()
    assert hasattr(tools, 'call_origin'), 'PTC method enforcement missing'
    from finance_multiagent.shared.errors import DomainError
    book = ledger.ExperimentLedger(tmp_path / 'db', cap='30', input_price='1', output_price='1')
    book.start('r', {})
    interface = tools.SnapshotTools(sample(), book, 'r', mode='ptc')
    with pytest.raises(DomainError):
        interface.invoke('snapshot_read', {'symbol': '600519.SH', 'dataset': 'market'})
    marker = tools.call_origin.set('ptc')
    try:
        assert interface.invoke('snapshot_read', {'symbol': '600519.SH', 'dataset': 'market'})['data']['close'] == 10
    finally:
        tools.call_origin.reset(marker)
    assert book.usage('r')['business_calls'] == 1


def test_provider_reservation_overflow_halts_even_after_restart(tmp_path):
    _, _, ledger, _, _ = api()
    path = tmp_path / 'db'
    book = ledger.ExperimentLedger(path, cap='30', input_price='1', output_price='1')
    book.start('r', {})
    book.reserve('r', 'a', 1, 1)
    with pytest.raises(ledger.BudgetStop):
        book.settle('a', {'input_tokens': 10, 'output_tokens': 10}, 1)
    reopened = ledger.ExperimentLedger(path, cap='30', input_price='1', output_price='1')
    assert reopened.usage('r')['tokens'] == 20
    with pytest.raises(ledger.BudgetStop, match='reservation'):
        reopened.reserve('r', 'b', 1, 1)


def test_unpriced_mode_records_tokens_without_claiming_zero_cost(tmp_path):
    _, _, ledger, _, _ = api()
    book = ledger.ExperimentLedger(tmp_path / 'db', cap=None, input_price=None, output_price=None)
    book.start('r', {})
    book.reserve('r', 'a', 1000, 1000)
    book.settle('a', {'input_tokens': 100, 'output_tokens': 20}, 10)
    assert book.usage('r')['tokens'] == 120
    assert book.usage('r')['cost_cny'] is None
    assert book.spending()['spent_cny'] is None
    assert book.spending()['unsettled'] == 0


def test_explicit_40_day_dataset_updates_task_and_preserves_default_60(tmp_path):
    dataset, _, _, tasks, _ = api()
    value = sample()
    for record in value['records'].values():
        record['prices'] = record['prices'][-40:]
    with pytest.raises(ValueError):
        dataset.freeze(value, tmp_path / 'wrong', allow_synthetic=True)
    value['price_days'] = 40
    dataset.freeze(value, tmp_path / 'short', allow_synthetic=True)
    loaded, _ = dataset.load(tmp_path / 'short')
    task = loaded['tasks.json'][-1]
    assert task['period'] == '40-trading-days'
    assert '40个' in task['instruction'] and '39个' in task['instruction']
    assert tasks.catalog()[-1]['period'] == '60-trading-days'


def test_no_cost_cap_allows_next_run_after_finalized_unknown_usage(tmp_path):
    _, _, ledger, _, _ = api()
    book = ledger.ExperimentLedger(tmp_path / 'db', cap=None, input_price=None, output_price=None)
    book.start('failed', {})
    book.reserve('failed', 'call1', 100, 100)
    book.unknown('call1')
    with pytest.raises(ledger.BudgetStop):
        book.reserve('failed', 'retry', 100, 100)
    book.finish('failed', {'success': False, 'failure': 'model_api_error'})
    book.start('next', {})
    book.reserve('next', 'call2', 100, 100)
    book.settle('call2', {'input_tokens': 50, 'output_tokens': 10}, 1)
    assert book.usage('failed')['tokens'] is None
    assert book.spending()['unsettled'] == 1
    assert book.usage('next')['tokens'] == 60
