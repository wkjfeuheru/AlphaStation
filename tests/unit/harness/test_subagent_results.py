import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from finance_multiagent.application.research.subagent_worker import Summary, ReviewSummary
from finance_multiagent.shared.errors import DomainError


@pytest.mark.parametrize('value', [
    {'summary': 'x' * 2001},
    {'summary': 'ok', 'missing': ['x' * 257]},
    {'summary': 'ok', 'missing': [str(i) for i in range(13)]},
])
def test_model_result_rejects_unbounded_fields(value):
    with pytest.raises(ValidationError):
        Summary.model_validate(value)


def test_review_reference_has_a_single_item_bound():
    with pytest.raises(ValidationError):
        ReviewSummary.model_validate({'summary': 'ok', 'reviewed_hash': 'a' * 64,
            'findings': [{'severity': 'blocker', 'location': 'data', 'reason': 'missing',
                          'evidence': ['ev_' + 'a' * 160]}]})


def test_utf8_and_json_escaping_count_toward_whole_result_budget():
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits, validate_result
    value = {'summary': '净利润' * 600, 'missing': ['\x00' * 256] * 12}
    assert len(json.dumps(value, ensure_ascii=False).encode('utf-8')) > 12288
    with pytest.raises(DomainError) as error:
        validate_result(value, Summary, ResultLimits())
    assert error.value.code == 'subagent_result_limit'


def test_host_assembled_results_are_measured_without_dropping_checks():
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits, validate_assembled
    result = {'summary': 'ok', 'missing': [], 'checks': [{'status': 'mismatch', 'value': 'x' * 66000}]}
    saved = deepcopy(result)
    with pytest.raises(DomainError) as error:
        validate_assembled(result, ResultLimits())
    assert error.value.code == 'subagent_result_limit'
    assert result == saved


def test_valid_result_deduplicates_exact_missing_without_changing_meaning():
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits, validate_result
    value = {'summary': '归母净利润下降 5%，不满足增长条件。', 'missing': ['币种未知', '币种未知', '口径未知']}
    result = validate_result(value, Summary, ResultLimits())
    assert result.missing == ['币种未知', '口径未知']
    assert result.summary == value['summary']


def test_parent_projection_preserves_all_statuses_and_blockers_with_bounded_details():
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits, project_tasks
    tasks = [{'id': f'tk_{i}', 'key': str(i), 'version': 1, 'status': 'SUCCEEDED',
              'result': {'result': {'summary': '业绩分析' * 500, 'missing': ['币种未知'],
                         'findings': [{'severity': 'blocker', 'reason': 'x' * 1200}]}}} for i in range(20)]
    original = deepcopy(tasks)
    cards = project_tasks(tasks, {t['id']: 'art_' + t['id'] for t in tasks}, ResultLimits())
    assert len(json.dumps(cards, ensure_ascii=False).encode()) <= 16384
    assert len(cards) == 20
    assert all(card['result']['blocker_count'] == 1 and card['result']['missing_count'] == 1 for card in cards)
    assert all(card['result']['result_ref'] for card in cards)
    assert tasks == original
    assert cards == project_tasks(tasks, {t['id']: 'art_' + t['id'] for t in tasks}, ResultLimits())


def test_projection_cannot_hide_required_statuses_to_fit_tiny_budget():
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits, project_tasks
    tasks = [{'id': 'tk_a', 'key': 'a', 'version': 1, 'status': 'WAITING', 'result': None}]
    with pytest.raises(DomainError) as error:
        project_tasks(tasks, {}, ResultLimits(), budget=1)
    assert error.value.code == 'context_overflow'


def test_projection_never_says_passed_for_unverified_checks():
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits, project_tasks
    tasks = [{'id': 'tk_a', 'version': 1, 'status': 'SUCCEEDED', 'result': {'result': {
        'summary': '分析完成', 'checks': [{'outcome': 'unverifiable'}]}}}]
    card, = project_tasks(tasks, {'tk_a': 'art_a'}, ResultLimits())
    assert card['result']['check_status'] == 'unverified'


def test_old_planner_prompt_is_projected_without_mutating_checkpoint_or_tool_pairs():
    from finance_multiagent.harness.capabilities.subagent.results import project_history
    initial = {'objective': '用户阈值 5%', 'version': 1, 'capabilities': {},
               'observations': {'tasks': [{'id': 'tk_a', 'result': {'summary': 'x' * 50000}}]}}
    messages = [{'role': 'user', 'content': json.dumps(initial)},
                {'role': 'assistant', 'tool_calls': [{'id': 'a', 'name': 'task', 'arguments': {}}]},
                {'role': 'tool', 'tool_call_id': 'a', 'content': json.dumps({
                    'task_id': 'tk_a', 'task_version': 1, 'result': {'summary': 'x' * 50000}})}]
    original = deepcopy(messages)
    cards = [{'id': 'tk_a', 'version': 1, 'status': 'SUCCEEDED', 'result': {'result_ref': 'art_a'}}]
    result = project_history(messages, cards)
    assert len(json.dumps(result)) < 1500
    assert json.loads(result[0]['content'])['objective'] == '用户阈值 5%'
    assert result[1] == messages[1] and result[2]['tool_call_id'] == 'a'
    assert messages == original


def test_host_reference_field_cannot_exceed_per_item_limit():
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits, validate_assembled
    with pytest.raises(DomainError) as error:
        validate_assembled({'summary': 'ok', 'provenance_ids': ['prv_' + 'a' * 200]}, ResultLimits())
    assert error.value.code == 'subagent_result_invalid'


@pytest.mark.parametrize('body', ['old result text', [1, 2], {'summary': 'old', 'missing': None, 'checks': None}])
def test_legacy_result_shapes_keep_a_readable_reference(body):
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits, project_tasks
    cards = project_tasks([{'id': 'tk_a', 'version': 1, 'status': 'SUCCEEDED', 'result': {'result': body}}],
                          {'tk_a': 'art_a'}, ResultLimits())
    assert cards[0]['result']['result_ref'] == 'art_a'
    assert cards[0]['result']['check_status'] == 'unverified'


def test_source_conflicts_remain_visible_in_task_index():
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits, project_tasks
    card, = project_tasks([{'id': 'tk_a', 'status': 'WAITING', 'source_conflicts': ['period', 'currency']}], {}, ResultLimits())
    assert card['source_conflict_count'] == 2


def test_changed_task_gets_optional_detail_before_unchanged_task():
    from finance_multiagent.harness.capabilities.subagent.results import ResultLimits, project_tasks, changed_tasks
    tasks = [{'id': key, 'version': 1, 'status': 'SUCCEEDED', 'result': {'result': {'summary': key * 500}}}
             for key in ('tk_a', 'tk_z')]
    history = [{'role': 'user', 'content': json.dumps({'objective': '研究', 'version': 1, 'capabilities': {},
        'observations': {'tasks': [{'id': 'tk_a', 'version': 1, 'status': 'SUCCEEDED'},
                                   {'id': 'tk_z', 'version': 1, 'status': 'RUNNING'}]}})}]
    changed = changed_tasks(tasks, history)
    assert changed == {'tk_z'}
    cards = project_tasks(tasks, {'tk_a': 'art_a', 'tk_z': 'art_z'}, ResultLimits(), budget=3000, changed=changed)
    assert 'summary' not in cards[0]['result']
    assert cards[1]['result']['summary'] == 'tk_z' * 500
