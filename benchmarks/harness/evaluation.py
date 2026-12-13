"""Independent Decimal oracle and deterministic grading. Never provided to agents."""
from collections import Counter
from decimal import Decimal, localcontext
import math
from statistics import mean, median

from .dataset import source_refs


def expected(snapshot, tasks):
    result = {}
    for task in tasks:
        rows = []
        for symbol in sorted(task['symbols']):
            record = snapshot['records'][symbol]
            years = record['financials']
            d = lambda year, field: Decimal(str(years[str(year)][field]))
            missing = []

            def ratio(a, b, name):
                if b <= 0:
                    missing.append(name + ':invalid_denominator')
                    return None
                return a / b

            revenue, profit = d(2025, 'revenue'), d(2025, 'net_profit')
            task_id = task['id']
            with localcontext() as ctx:
                ctx.prec = 36
                if task_id == 'T1':
                    m = {f'yoy_{year}': ratio(d(year, 'revenue') - d(year - 1, 'revenue'), d(year - 1, 'revenue'), f'yoy_{year}') for year in [2024, 2025]}
                    base = ratio(revenue, d(2023, 'revenue'), 'cagr')
                    if base is not None and base < 0:
                        missing.append('cagr:invalid_denominator')
                        base = None
                    m['cagr'] = None if base is None else base.sqrt() - 1
                elif task_id == 'T2':
                    m = {'net_margin': ratio(profit, revenue, 'net_margin'), 'debt_ratio': ratio(d(2025, 'liabilities'), d(2025, 'assets'), 'debt_ratio')}
                elif task_id == 'T3':
                    growth = ratio(revenue - d(2024, 'revenue'), d(2024, 'revenue'), 'revenue_growth')
                    cash = ratio(d(2025, 'operating_cashflow'), profit, 'cashflow_ratio') if growth is not None and growth > 0 else None
                    if growth is None or growth <= 0:
                        missing.append('cashflow_ratio:not_applicable')
                    m = {'revenue_growth': growth, 'cashflow_ratio': cash}
                elif task_id in {'T4', 'T5'}:
                    cap = Decimal(str(record['market']['market_cap']))
                    m = {'pe': ratio(cap, profit, 'pe')} if task_id == 'T4' else {
                        name: ratio(cap, profit * scale, name) for name, scale in [('pe_down', Decimal('.9')), ('pe_base', Decimal(1)), ('pe_up', Decimal('1.1'))]}
                    if task_id == 'T5':
                        m['rank_change'] = 0
                else:
                    prices = [Decimal(str(p['close'])) for p in record['prices']]
                    changes = [(b - a) / a for a, b in zip(prices, prices[1:])]
                    average = sum(changes) / len(changes)
                    variance = sum((v - average) ** 2 for v in changes) / (len(changes) - 1)
                    drawdowns = [prices[i] / max(prices[:i + 1]) - 1 for i in range(len(prices))]
                    m = {'return': prices[-1] / prices[0] - 1, 'max_drawdown': min(drawdowns), 'annual_volatility': (variance * 252).sqrt()}
            if task_id == 'T1':
                refs = source_refs(snapshot, symbol, 'financials', fields=['revenue'])
            elif task_id == 'T2':
                refs = source_refs(snapshot, symbol, 'financials', fields=['revenue', 'net_profit', 'assets', 'liabilities'], years=['2025'])
            elif task_id == 'T3':
                refs = source_refs(snapshot, symbol, 'financials', fields=['revenue'], years=['2024', '2025'])
                if growth is not None and growth > 0:
                    refs += source_refs(snapshot, symbol, 'financials', fields=['net_profit', 'operating_cashflow'], years=['2025'])
            elif task_id in {'T4', 'T5'}:
                refs = source_refs(snapshot, symbol, 'market') + source_refs(snapshot, symbol, 'financials', fields=['net_profit'], years=['2025'])
            else:
                refs = source_refs(snapshot, symbol, 'prices')
            rows.append({'symbol': symbol, 'period': task['period'], 'metrics': {k: None if v is None else float(v) for k, v in m.items()},
                         'source_refs': sorted(set(refs)), 'missing': sorted(missing)})
        ranking, selected, summary = [], [], {}
        metric = {'T1': 'cagr', 'T2': 'net_margin', 'T4': 'pe', 'T5': 'pe_up', 'T6': 'max_drawdown'}.get(task['id'])
        if metric:
            def order(row):
                value = row['metrics'][metric]
                if value is None:
                    return (1, 0, row['symbol'])
                key = -value if task['id'] in {'T1', 'T2'} else abs(value) if task['id'] == 'T6' else value
                return (0, key, row['symbol'])
            ranking = [row['symbol'] for row in sorted(rows, key=order)]
        if task['id'] == 'T2':
            selected = [r['symbol'] for r in rows if r['metrics']['debt_ratio'] is not None and r['metrics']['debt_ratio'] > .5]
        elif task['id'] == 'T3':
            selected = [r['symbol'] for r in rows if r['metrics']['cashflow_ratio'] is not None and r['metrics']['cashflow_ratio'] >= 1]
        elif task['id'] == 'T4':
            values = [r['metrics']['pe'] for r in rows if r['metrics']['pe'] is not None]
            midpoint = median(values) if values else None
            summary['median_pe'] = midpoint
            selected = [r['symbol'] for r in rows if r['metrics']['pe'] is not None and r['metrics']['pe'] < midpoint]
        result[task['id']] = {'task_id': task['id'], 'rows': rows, 'ranking': ranking, 'selected': selected, 'summary': summary}
    return result


def _equal(actual, wanted):
    if isinstance(wanted, dict):
        return isinstance(actual, dict) and actual.keys() == wanted.keys() and all(_equal(actual[k], v) for k, v in wanted.items())
    if isinstance(wanted, list):
        return isinstance(actual, list) and len(actual) == len(wanted) and all(_equal(a, b) for a, b in zip(actual, wanted))
    if type(wanted) in (int, float):
        return type(actual) in (int, float) and math.isfinite(actual) and abs(actual - wanted) <= max(1e-6, abs(wanted) * 1e-4)
    return type(actual) is type(wanted) and actual == wanted


def grade(task, answer, truth, observed_refs):
    errors = []
    if not isinstance(answer, dict):
        return {'success': False, 'failure': 'answer_incorrect', 'errors': ['answer must be JSON object']}
    wanted_keys = set(truth)
    if set(answer) != wanted_keys:
        errors.append('top-level fields mismatch')
    for key in wanted_keys - {'rows'}:
        if not _equal(answer.get(key), truth[key]):
            errors.append(key + ': incorrect')
    rows = answer.get('rows')
    if not isinstance(rows, list) or len(rows) != len(truth['rows']):
        errors.append('incomplete rows')
    else:
        for row, expected_row in zip(rows, truth['rows']):
            if not isinstance(row, dict) or set(row) != set(expected_row):
                errors.append('row schema mismatch')
                continue
            for key in expected_row.keys() - {'source_refs'}:
                if not _equal(row.get(key), expected_row[key]):
                    errors.append(f'{expected_row["symbol"]}/{key}: incorrect')
            refs = row.get('source_refs')
            if (not isinstance(refs, list) or any(not isinstance(r, str) for r in refs) or not refs
                    or not set(expected_row['source_refs']) <= set(refs) or not set(refs) <= set(observed_refs)):
                errors.append(f'{expected_row["symbol"]}: missing or unread evidence')
    evidence_error = any('evidence' in e or 'incomplete' in e for e in errors)
    return {'success': not errors, 'failure': ('incomplete_or_missing_evidence' if evidence_error else 'answer_incorrect') if errors else None, 'errors': errors}


def execution_errors(task, snapshot, reads):
    if task['id'] != 'T3':
        return []
    revenues, cashflows, errors = set(), set(), []
    for read in reads:
        if read.get('dataset') != 'financials':
            continue
        symbol = read['symbol']
        fields = set(read.get('fields', ['revenue', 'net_profit', 'operating_cashflow', 'assets', 'liabilities']))
        if {'net_profit', 'operating_cashflow'} & fields:
            years = snapshot['records'][symbol]['financials']
            if symbol not in revenues or years['2024']['revenue'] <= 0 or years['2025']['revenue'] <= years['2024']['revenue']:
                errors.append(symbol + ': cashflow fields read before positive-growth screening')
            if {'net_profit', 'operating_cashflow'} <= fields:
                cashflows.add(symbol)
        if 'revenue' in fields:
            revenues.add(symbol)
    required_cash = {symbol for symbol in task['symbols'] if snapshot['records'][symbol]['financials']['2024']['revenue'] > 0
                     and snapshot['records'][symbol]['financials']['2025']['revenue'] > snapshot['records'][symbol]['financials']['2024']['revenue']}
    if not set(task['symbols']) <= revenues or not required_cash <= cashflows:
        errors.append('conditional data acquisition incomplete')
    return errors


def summarize(rows, *, planned=None):
    if planned is None:
        from .tasks import schedule
        planned = len(schedule())
    def group(values):
        known = [r['tokens'] for r in values if r.get('tokens') is not None]
        times = [r['elapsed_ms'] for r in values if r.get('elapsed_ms') is not None]
        return {'started': len(values), 'successes': sum(r.get('success') is True for r in values),
                'business_calls': sum(r.get('business_calls', 0) for r in values),
                'logical_business_calls': sum(r.get('logical_business_calls', r.get('business_calls', 0)) for r in values),
                'success_rate': sum(r.get('success') is True for r in values) / len(values) if values else None,
                'known_tokens_total': sum(r.get('known_tokens', r.get('tokens') or 0) for r in values),
                'known_tokens_mean': mean(known) if known else None,
                'unknown_usage_runs': len(values) - len(known), 'mean_ms': mean(times) if times else None,
                'median_ms': median(times) if times else None,
                'failures': dict(Counter(r.get('failure', 'interrupted') for r in values if not r.get('success')))}
    pairs = {}
    for row in rows:
        pairs.setdefault((row['task'], row['repeat']), {})[row['mode']] = row
    successes = [p for p in pairs.values() if set(p) == {'direct', 'ptc'} and all(r.get('success') for r in p.values())]
    known = [p for p in successes if all(r.get('tokens') is not None for r in p.values())]
    return {'planned': planned, 'started': len(rows), 'not_started': planned - len(rows),
            'groups': {mode: group([r for r in rows if r['mode'] == mode]) for mode in ['direct', 'ptc']},
            'tasks': {task: {mode: group([r for r in rows if r['task'] == task and r['mode'] == mode]) for mode in ['direct', 'ptc']}
                      for task in sorted({r['task'] for r in rows})},
            'paired_success': {'count': len(successes), 'known_usage_pairs': len(known),
                               'mean_tokens_saved': mean(p['direct']['tokens'] - p['ptc']['tokens'] for p in known) if known else None,
                               'mean_ms_saved': mean(p['direct']['elapsed_ms'] - p['ptc']['elapsed_ms'] for p in successes) if successes else None}}
