"""Pure, source-addressable net-profit comparison; also a standalone sandbox CLI."""
from decimal import Decimal, InvalidOperation, localcontext
import json
import os
from pathlib import Path
import re
import sys

if __package__:
    from finance_multiagent.agents.skills.financial_modeling.scripts.growth import calculate, reporting_period
else:
    sys.path.insert(0, str(Path(os.environ.get('FM_SKILLS_DIR', '/opt/fma/skills')) / 'financial_modeling/scripts'))
    from growth import calculate, reporting_period

MEASURES = {
    'parent_net_profit': {'归母净利润', '归属于母公司所有者的净利润', '归属于母公司股东的净利润', '归属于上市公司股东的净利润'},
    'net_profit': {'净利润'},
    'parent_net_profit_excl_nonrecurring': {'扣非归母净利润', '归属于上市公司股东的扣除非经常性损益的净利润',
                                          '扣除非经常性损益后的归属于母公司所有者的净利润'},
}
SCALES = {'元': Decimal(1), '万元': Decimal(10000), '亿元': Decimal(100000000)}
CONTEXT = ('currency', 'consolidation', 'accounting_basis', 'window')


class InputIssue(ValueError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


def number(value):
    if value is None or value in ('', '--', '—', 'N/A'):
        raise InputIssue('missing_value', '金额缺失，不能按零处理')
    if isinstance(value, (float, bool)):
        raise InputIssue('invalid_number', '金额必须为十进制字符串、整数或 Decimal')
    try:
        result = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        raise InputIssue('invalid_number', '金额格式无效') from None
    if not result.is_finite():
        raise InputIssue('invalid_number', '金额必须有限')
    return result


def text(value):
    result = format(value, 'f')
    return result.rstrip('0').rstrip('.') if '.' in result else result


def date_for(period):
    parsed = reporting_period(period)
    return str(parsed.year) + {1:'0331', 2:'0630', 3:'0930', 4:'1231'}[parsed.last_quarter]


def pointer(value):
    return value.replace('~', '~0').replace('/', '~1')


def observation(entity, period, measure, refs, materials):
    candidates = []
    for ref in refs:
        raw = materials.get(ref)
        if not isinstance(raw, dict):
            raise InputIssue('missing_material', '缺少已冻结的来源材料：' + ref)
        columns, rows = raw.get('columns'), raw.get('datas')
        prefix = '/datas'
        if rows is None and isinstance(raw.get('data'), dict):
            rows = raw['data'].get('datas'); prefix = '/data/datas'
        if not isinstance(columns, list) or not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise InputIssue('unknown_structure', '未登记的财务结果结构')
        for index, row in enumerate(rows):
            if row.get('股票代码') != entity:
                continue
            for col in columns:
                if not isinstance(col, dict):
                    raise InputIssue('unknown_structure', '列元数据无效')
                key = col.get('key')
                if not isinstance(key, str):
                    continue
                label = col.get('index_name', '')
                if not isinstance(label, str):
                    raise InputIssue('unknown_structure', '指标名称必须为字符串')
                metric = re.sub(r'[:：](合并报表|母公司报表)$', '', label)
                if metric not in MEASURES[measure]:
                    continue
                stamped = str(col.get('timestamp', '')).replace('-', '')
                in_key = re.search(r'\[(\d{8})\]', key)
                if stamped and in_key and stamped != in_key[1]:
                    raise InputIssue('ambiguous_period', '列日期与字段日期冲突')
                if (stamped or (in_key[1] if in_key else '')) != date_for(period):
                    continue
                context = {name: col.get(name) for name in CONTEXT}
                if label.endswith((':合并报表', '：合并报表')):
                    if context['consolidation'] not in (None, 'consolidated'):
                        raise InputIssue('incomparable', '合并范围元数据冲突')
                    context['consolidation'] = 'consolidated'
                unknown = {'', 'unknown', 'n/a', 'none', 'null', '--', '未知', '未披露'}
                missing = [name for name, value in context.items()
                           if not isinstance(value, str) or value.strip().casefold() in unknown]
                if missing:
                    raise InputIssue('missing_context', '来源未提供：' + ', '.join(missing))
                unit = col.get('unit')
                if unit not in SCALES:
                    raise InputIssue('unknown_unit', '未登记的金额单位')
                amount = number(row.get(key))
                with localcontext() as decimal_context:
                    decimal_context.prec = 28
                    scaled = amount * SCALES[unit]
                candidates.append({'value': text(scaled), 'context': {**context, 'entity': entity,
                    'period': period, 'unit': 'currency', 'scale': '1',
                    'basis': context['consolidation']+'_'+context['window'],
                    'revision': col.get('revision'), 'measure': measure},
                    'source_ref': ref, 'pointer': f'{prefix}/{index}/{pointer(key)}',
                    'column': key, 'original_value': text(amount), 'original_unit': unit,
                    'mapping_rule': 'iwencai.net-profit.v1'})
    if not candidates:
        raise InputIssue('missing_measure', '未找到该公司、期间及净利润口径的唯一数据')
    signatures = {json.dumps([item['value'], item['context']], sort_keys=True) for item in candidates}
    if len(signatures) != 1:
        raise InputIssue('ambiguous_value', '存在冲突记录或重述版本，不能自动择一')
    selected = candidates[0]
    selected['supporting_refs'] = list(dict.fromkeys(item['source_ref'] for item in candidates))
    return selected


def compare_net_profit(request, materials):
    current, base = request.get('current_period'), request.get('base_period')
    measure = request.get('measure', 'parent_net_profit')
    window = request.get('window')
    companies = request.get('companies')
    if (measure not in MEASURES or window not in {'annual', 'cumulative', 'single_quarter'}
            or not isinstance(current, str) or not isinstance(base, str)
            or not isinstance(companies, list) or not companies
            or any(not isinstance(company, dict) for company in companies)):
        raise ValueError('明确公司、两期期间、期间类型和净利润口径后才能计算')
    a, b = reporting_period(current, window), reporting_period(base, window)
    if (a.year-b.year != 1 or a.first_quarter != b.first_quarter or a.last_quarter != b.last_quarter
            or a.granularity != b.granularity or (window == 'annual') != (a.granularity == 'year')):
        raise ValueError('同比需要相邻年度的相同报告窗口')
    names = [company.get('entity') for company in companies]
    if any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9-]+\.[A-Z]+', name) for name in names) or len(set(names)) != len(names):
        raise ValueError('公司必须使用唯一、包含交易市场的代码')
    comparisons, excluded = [], []
    for company in companies:
        entity = company['entity']
        refs = company.get('input_refs')
        if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) for ref in refs):
            raise ValueError('每家公司须提供已冻结的来源引用')
        try:
            latest = observation(entity, current, measure, refs, materials)
            previous = observation(entity, base, measure, refs, materials)
            for dimension in (*CONTEXT, 'revision', 'measure'):
                if latest['context'][dimension] != previous['context'][dimension]:
                    raise InputIssue('incomparable', '两期口径不一致：' + dimension)
            if latest['context']['consolidation'] != 'consolidated' or latest['context']['window'] != window:
                raise InputIssue('incomparable', '来源报告范围与请求不一致')
            if number(previous['value']) <= 0:
                raise InputIssue('nonpositive_base', '零或负基期不计算常规同比百分比')
            calculated = calculate('yoy', latest, previous)
            comparisons.append({'entity': entity, 'measure': measure, 'growth_rate': calculated['value'],
                                'inputs': [latest, previous], 'context': calculated['context']})
        except InputIssue as error:
            excluded.append({'entity': entity, 'code': error.code, 'reason': str(error), 'input_refs': refs})
    dimensions = {tuple(row['context'][key] for key in CONTEXT) for row in comparisons}
    can_rank = len(comparisons) >= 2 and len(dimensions) == 1
    ranking = sorted(comparisons, key=lambda row: (-Decimal(row['growth_rate']), row['entity'])) if can_rank else []
    limitations = [item['entity']+': '+item['reason'] for item in excluded]
    if not can_rank:
        limitations.append('有效可比公司不足两家，或跨公司口径不同；不生成排名')
    return {'schema_version': 2, 'status': 'unavailable' if not comparisons else 'partial' if excluded or len(dimensions)>1 else 'ok',
            'measure': measure, 'current_period': current, 'base_period': base, 'window': window,
            'comparisons': comparisons, 'excluded': excluded, 'ranking': ranking,
            'input_refs': list(dict.fromkeys(ref for company in companies for ref in company['input_refs'])),
            'metrics': [{'key': row['entity']+'.net_profit_yoy', 'value': row['growth_rate'], 'unit': 'ratio',
                         'input_refs': list(dict.fromkeys(item['source_ref'] for item in row['inputs']))}
                        for row in comparisons],
            'charts': [], 'assumptions': {'default_measure': 'measure' not in request},
            'checks': [{'entity': row['entity'], 'comparable': True} for row in comparisons], 'limitations': limitations}


def main():
    request_path, index_path, output_path = map(Path, sys.argv[1:4])
    request = json.loads(request_path.read_text(encoding='utf-8'))
    index = json.loads(index_path.read_text(encoding='utf-8'))
    folder = index_path.resolve().parent
    materials = {}
    for company in request['companies']:
        for ref in company['input_refs']:
            if ref not in index:
                continue
            source = (folder / index[ref]).resolve()
            if not source.is_relative_to(folder):
                raise ValueError('冻结材料路径越界')
            materials[ref] = json.loads(source.read_text(encoding='utf-8'), parse_float=Decimal)
    result = compare_net_profit(request, materials)
    output_path.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2), encoding='utf-8')
    print(json.dumps({'status': result['status'], 'valid': len(result['comparisons']), 'excluded': result['excluded']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
