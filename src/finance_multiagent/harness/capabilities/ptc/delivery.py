"""Opt-in structured research delivery using host-observed evidence only."""
from dataclasses import dataclass
from ...core.completion import decode_result, validate_result


@dataclass(frozen=True)
class ResearchCapture:
    envelope: dict
    references: dict[str, set[str]]
    contracts: dict[str, str]


def verify_delivery(state, context, specs):
    """Revalidate the saved program receipt on first delivery and on finishing recovery."""
    if not state.get('completion_source'):
        return None
    saved = state['capability_state'].get('ptc', {})
    contracts = saved.get('contracts', {})
    allowed = set(context.run.allowed_tools) - set(context.run.denied_tools)
    current = {spec.name: spec.fingerprint for spec in specs}
    if (not contracts or not {'execute_code', *contracts} <= allowed
            or any(current.get(key) != value for key, value in contracts.items())):
        return 'partial', 'permission_denied'
    for row in state['structured']['rows']:
        observed = saved.get('references', {}).get(row['symbol'], [])
        if not row['source_refs'] or not set(row['source_refs']) <= set(observed):
            return 'partial', 'program_result_invalid'


def _check_metrics(row, required):
    metrics, missing = row.get('metrics'), row.get('missing')
    if not isinstance(metrics, dict) or set(metrics) != set(required):
        raise ValueError('metrics must contain exactly ' + ', '.join(required))
    if not isinstance(missing, list):
        raise ValueError('missing must be an array')
    marked = set()
    for entry in missing:
        name, _, reason = entry.partition(':') if isinstance(entry, str) else ('', '', '')
        if name not in metrics or name in marked or reason not in ('invalid_denominator', 'not_applicable'):
            raise ValueError('missing requires one metric:invalid_denominator or metric:not_applicable per null')
        marked.add(name)
    inconsistent = {name for name, value in metrics.items() if value is None} ^ marked
    if inconsistent:
        raise ValueError('missing must match null metrics exactly. Check ' + ', '.join(sorted(inconsistent)))


def assemble(summary, schema, references):
    value = decode_result(summary)
    changes = set()
    # Some programs serialize research.result() into a second envelope.
    if isinstance(value, dict) and set(value) == {'summary', 'missing'} and value['missing'] == []:
        value = decode_result(value['summary'])
        changes.add('unwrapped_envelope')
    if not isinstance(value, dict) or not isinstance(value.get('rows'), list):
        raise ValueError('expected a research object with rows')
    props = schema['properties']
    fields = props['rows']['items']['properties']
    if '_diag' in value and '_diag' not in props:
        del value['_diag']
        changes.add('separated_debug')
    if 'task_id' not in value and 'const' in props['task_id']:
        value['task_id'] = props['task_id']['const']
        changes.add('task_id')
    seen = set()
    for row in value['rows']:
        if not isinstance(row, dict) or not isinstance(row.get('symbol'), str):
            raise ValueError('missing symbol')
        symbol = row['symbol']
        allowed = references.get(symbol)
        if not allowed or symbol in seen:
            raise ValueError('duplicate symbol or missing evidence')
        seen.add(symbol)
        _check_metrics(row, fields['metrics']['required'])
        if 'period' not in row and 'const' in fields['period']:
            row['period'] = fields['period']['const']
            changes.add('period')
        if 'source_refs' not in row:
            row['source_refs'] = sorted(allowed)
            changes.add('source_refs')
        refs = row['source_refs']
        if not isinstance(refs, list) or not refs or not all(isinstance(ref, str) and ref in allowed for ref in refs):
            raise ValueError('unverified evidence')
    if [row['symbol'] for row in value['rows']] != sorted(seen):
        value['rows'].sort(key=lambda row: row['symbol'])
        changes.add('row_order')
    return validate_result(value, schema), sorted(changes)

