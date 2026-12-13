"""Only frozen inputs and independent arithmetic are available to the measured agent."""
from copy import deepcopy
from contextvars import ContextVar
import math
from statistics import stdev, median
from threading import Lock

from .dataset import digest, source_refs
from .tasks import output_object

call_origin = ContextVar('benchmark_call_origin', default='direct')


def calculate(args):
    operation = args['operation']
    values = args['values']
    if not values or len(values) > 500 or any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
        raise ValueError('finite numeric values required')
    if operation == 'ratio' and len(values) == 2:
        return {'value': values[0] / values[1] if values[1] > 0 else None}
    if operation == 'growth' and len(values) == 3:
        a, b, c = values
        return {'yoy_2024': b / a - 1 if a > 0 else None,
                'yoy_2025': c / b - 1 if b > 0 else None,
                'cagr': math.sqrt(c / a) - 1 if a > 0 and c >= 0 else None}
    if operation == 'scenario' and len(values) == 2:
        cap, profit = values
        return {name: cap / (profit * factor) if profit > 0 else None
                for name, factor in [('pe_down', .9), ('pe_base', 1), ('pe_up', 1.1)]}
    if operation == 'median':
        return {'value': median(values)}
    if operation == 'risk' and len(values) >= 3 and min(values) > 0:
        peak, drawdown = values[0], 0
        for price in values:
            peak = max(peak, price)
            drawdown = min(drawdown, price / peak - 1)
        returns = [values[i] / values[i - 1] - 1 for i in range(1, len(values))]
        return {'return': values[-1] / values[0] - 1, 'max_drawdown': drawdown,
                'annual_volatility': stdev(returns) * math.sqrt(252)}
    raise ValueError('operation or vector length invalid')


READ_SCHEMA = {'type': 'object', 'properties': {'symbol': {'type': 'string'},
    'dataset': {'enum': ['financials', 'market', 'prices']},
    'fields': {'type': 'array', 'items': {'type': 'string', 'enum':
        ['revenue', 'net_profit', 'operating_cashflow', 'assets', 'liabilities']},
        'minItems': 1, 'uniqueItems': True}},
    'required': ['symbol', 'dataset'], 'additionalProperties': False,
    'if': {'properties': {'dataset': {'enum': ['market', 'prices']}}},
    'then': {'not': {'required': ['fields']}}}
CALC_SCHEMA = {'type': 'object', 'properties': {'operation': {'enum': ['ratio', 'growth', 'scenario', 'median', 'risk']},
    'values': {'type': 'array', 'minItems': 1, 'maxItems': 500, 'items': {'type': 'number'}}},
    'required': ['operation', 'values'], 'additionalProperties': False}


NUMBER = {'type': ['number', 'null']}
CALC_OUTPUT = {'oneOf': [output_object({key: NUMBER for key in keys}) for keys in [
    ['value'], ['yoy_2024', 'yoy_2025', 'cagr'], ['pe_down', 'pe_base', 'pe_up'],
    ['return', 'max_drawdown', 'annual_volatility']]]}
READ_OUTPUT = output_object({
    'symbol': {'type': 'string'}, 'dataset': {'enum': ['financials', 'market', 'prices']},
    'as_of': {'type': 'string'}, 'currency': {'type': 'string'}, 'amount_unit': {'type': 'string'},
    'adjustment': {'type': 'string'}, 'source_refs': {'type': 'array', 'items': {'type': 'string'}},
    'data': {'anyOf': [
        {'type': 'object', 'patternProperties': {'^20[0-9]{2}$': {'type': 'object', 'additionalProperties': NUMBER}}, 'additionalProperties': False},
        output_object({'close': NUMBER, 'market_cap': NUMBER, 'date': {'type': 'string'}}),
        {'type': 'array', 'items': output_object({'date': {'type': 'string'}, 'close': NUMBER})}]}})


class SnapshotTools:
    def __init__(self, snapshot, book, run_id, *, mode='direct'):
        self.snapshot, self.book, self.run_id = snapshot, book, run_id
        self.mode = mode
        self.observed_refs = set()
        self.reads = []
        self.lock = Lock()

    def read(self, args):
        symbol, dataset = args['symbol'], args['dataset']
        if symbol not in self.snapshot['symbols'] or dataset not in {'financials', 'market', 'prices'}:
            raise ValueError('unknown symbol or dataset')
        record = self.snapshot['records'][symbol]
        value = deepcopy(record[dataset])
        if 'fields' in args:
            if dataset != 'financials':
                raise ValueError('fields only applies to financials')
            requested = args['fields']
            if not set(requested) <= {'revenue', 'net_profit', 'operating_cashflow', 'assets', 'liabilities'}:
                raise ValueError('unknown financial field')
            value = {year: {k: v for k, v in row.items() if k in requested} for year, row in value.items()}
        refs = source_refs(self.snapshot, symbol, dataset, fields=args.get('fields'))
        self.observe_read(args, refs)
        return {'symbol': symbol, 'dataset': dataset, 'as_of': self.snapshot['as_of'],
                'currency': 'CNY', 'amount_unit': 'yuan', 'adjustment': 'qfq',
                'source_refs': refs, 'data': value}

    def observe_read(self, args, refs):
        # The execution grader must see conditional reads even on receipt hits.
        with self.lock:
            self.observed_refs.update(refs)
            self.reads.append(deepcopy(args))

    def invoke(self, name, args):
        from finance_multiagent.shared.errors import DomainError
        from .ledger import BudgetStop
        if self.mode == 'ptc' and call_origin.get() != 'ptc':
            raise DomainError('invalid_argument', 'PTC arm must call business tools inside execute_code')
        try:
            self.book.business_call(self.run_id)
        except BudgetStop:
            raise DomainError('budget_exceeded', 'benchmark business call limit') from None
        try:
            value = self.read(args) if name == 'snapshot_read' else calculate(args) if name == 'calculate' else None
            if value is None:
                raise ValueError('unknown business tool')
        except (ValueError, KeyError, ArithmeticError) as exc:
            self.book.event(self.run_id, {'type': 'business.failed', 'tool': name, 'code': 'invalid_argument'})
            raise DomainError('invalid_argument', str(exc)) from None
        self.book.event(self.run_id, {'type': 'business.result', 'tool': name, 'origin': call_origin.get(), 'arguments': args, 'result': value})
        return value

    def specs(self):
        from finance_multiagent.harness.tools.registry import ToolSpec
        return [ToolSpec(name, description, schema, lambda args, ctx, n=name: self.invoke(n, args),
                         read_only=True, caller_modes=frozenset({'direct', 'ptc'}), resource_policy='application',
                         output_schema=READ_OUTPUT if name == 'snapshot_read' else CALC_OUTPUT)
                for name, description, schema in [
                    ('snapshot_read', f'Read frozen financials (2023/2024/2025, revenue/net_profit/operating_cashflow/assets/liabilities), market (close/market_cap/date), or {self.snapshot.get("price_days", 60)} adjusted daily prices. Optional fields selects financial fields. Returns data and source_refs at top level. Financials: data["2025"].net_profit; market: data.market_cap; prices: data is [{{date,close}},...]. Preserve source_refs alongside each symbol.', READ_SCHEMA),
                    ('calculate', 'Deterministic calculations, ratios as decimals. growth=[2023,2024,2025 revenues] -> {yoy_2024,yoy_2025,cagr}; ratio=[numerator,denominator] -> {value}; scenario=[market_cap,profit] -> {pe_down,pe_base,pe_up} for profit factors 0.9/1/1.1; risk=ordered prices -> {return,max_drawdown,annual_volatility}; median=values -> {value}. Nonpositive denominators return null. Example: ratio([1,4]) returns {"value":0.25}, not result or ratio fields.', CALC_SCHEMA)]]

    def adapters(self):
        from finance_multiagent.harness.tools.adapter import CallableTool
        return [CallableTool(spec.name, spec.description, spec.schema, lambda args, s=spec: s.handler(args, None), trusted_spec=spec)
                for spec in self.specs()]

    def manifest(self):
        return {spec.name: digest({'description': spec.description, 'schema': spec.schema, 'output_schema': spec.output_schema}) for spec in self.specs()}
