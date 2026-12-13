from copy import deepcopy
from decimal import Decimal
import pytest


from support.profit_data import material, request


def compare(*args):
    from finance_multiagent.application.finance.profit_comparison import compare_net_profit
    return compare_net_profit(*args)


def test_exact_decimal_and_traceable_ranking():
    result = compare(request(('600519.SH','prv_a'),('000858.SZ','prv_b')),
                     {'prv_a': material(), 'prv_b': material('000858.SZ','150','100')})
    assert result['status'] == 'ok'
    assert [r['entity'] for r in result['ranking']] == ['000858.SZ','600519.SH']
    assert result['comparisons'][0]['growth_rate'] == '0.2'
    assert result['comparisons'][0]['inputs'][0]['pointer'].startswith('/datas/0/')
    assert result['schema_version'] == 2 and len(result['metrics']) == 2


@pytest.mark.parametrize('value,code', [('0','nonpositive_base'),('-10','nonpositive_base'),
                                      (None,'missing_value'),('NaN','invalid_number'),('Infinity','invalid_number')])
def test_invalid_company_is_not_zero_filled_or_ranked(value, code):
    result=compare(request(('600519.SH','a'),('000858.SZ','b')),
                   {'a':material(base=value),'b':material('000858.SZ')})
    assert result['status']=='partial' and result['ranking']==[]
    assert result['excluded'][0]['code']==code
    assert len(result['comparisons'])==1


@pytest.mark.parametrize('field', ['currency','consolidation','accounting_basis','window'])
def test_missing_context_is_not_inferred_from_question(field):
    raw=material()
    for col in raw['columns']:col.pop(field)
    result=compare(request(('600519.SH','a')),{'a':raw})
    assert result['status']=='unavailable'
    assert result['excluded'][0]['code']=='missing_context'


def test_unknown_metadata_placeholder_is_not_comparability_evidence():
    raw=material()
    for col in raw['columns']:col['accounting_basis']='unknown'
    assert compare(request(('600519.SH','a')),{'a':raw})['excluded'][0]['code']=='missing_context'


def test_unit_conversion_conflicts_and_duplicate_rows():
    raw=material(current='1.2',base='10000');raw['columns'][0]['unit']='万元'
    assert compare(request(('600519.SH','a')),{'a':raw})['comparisons'][0]['growth_rate']=='0.2'
    raw['columns'][0]['currency']='USD'
    assert compare(request(('600519.SH','a')),{'a':raw})['excluded'][0]['code']=='incomparable'
    raw=material(); raw['datas'].append(deepcopy(raw['datas'][0]))
    raw['datas'][1]['归属于母公司所有者的净利润[20251231]']='130'
    assert compare(request(('600519.SH','a')),{'a':raw})['excluded'][0]['code']=='ambiguous_value'


def test_metric_aliases_do_not_mix_and_request_requires_explicit_periods():
    raw=material()
    for col in raw['columns']:col['index_name']='净利润'
    assert compare(request(('600519.SH','a')),{'a':raw})['excluded'][0]['code']=='missing_measure'
    with pytest.raises(ValueError):compare({'companies':[]},{})
    bad=request(('600519.SH','a'));bad['base_period']='2023'
    with pytest.raises(ValueError):compare(bad,{'a':material()})


def test_no_binary_float_coercion_or_revision_guess():
    raw=material(current=Decimal('120.0000000000000001'))
    assert compare(request(('600519.SH','a')),{'a':raw})['comparisons'][0]['growth_rate']=='0.200000000000000001'
    raw['columns'][0]['revision']='restated';raw['columns'][1]['revision']='original'
    assert compare(request(('600519.SH','a')),{'a':raw})['excluded'][0]['code']=='incomparable'


def test_malformed_metadata_is_reported_per_company():
    raw=material();raw['columns'][0]['index_name']=None
    result=compare(request(('600519.SH','a')), {'a':raw})
    assert result['excluded'][0]['code']=='unknown_structure'
    with pytest.raises(ValueError):compare(request(('600519','a')), {'a':material()})


def test_nested_rows_explicit_measure_and_cross_company_currency():
    raw=material()
    raw['data']={'datas':raw.pop('datas')}
    for col in raw['columns']:col['index_name']='净利润'
    spec={**request(('600519.SH','a')), 'measure':'net_profit'}
    result=compare(spec, {'a':raw})
    assert result['comparisons'][0]['inputs'][0]['pointer'].startswith('/data/datas/0/')
    other=material('000858.SZ')
    for col in other['columns']:col['currency']='USD'
    result=compare(request(('600519.SH','a'),('000858.SZ','b')), {'a':material(),'b':other})
    assert result['status']=='partial' and not result['ranking']


def test_quarter_period_cannot_mix_cumulative_with_single_quarter():
    raw=material()
    for col in raw['columns']:col['window']='cumulative'
    spec={**request(('600519.SH','a')), 'current_period':'2025Q4', 'base_period':'2024Q4', 'window':'cumulative'}
    assert compare(spec, {'a':raw})['comparisons'][0]['growth_rate']=='0.2'
    spec['window']='single_quarter'
    assert compare(spec, {'a':raw})['excluded'][0]['code']=='incomparable'
