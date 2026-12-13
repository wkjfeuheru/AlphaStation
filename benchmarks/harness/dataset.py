"""Immutable snapshots with source-cell bindings; preparation never invents data."""
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path

from .tasks import SYMBOLS, catalog


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':')).encode('utf-8')


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('wb') as handle:
        handle.write(encoded(value))
        handle.flush()
        import os
        os.fsync(handle.fileno())
    temporary.replace(path)


def pointer(value, path):
    if not path.startswith('/'):
        raise ValueError('binding requires a JSON pointer')
    for part in path[1:].split('/'):
        part = part.replace('~1', '/').replace('~0', '~')
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


def binding_value(sources, binding):
    raw = pointer(sources[binding['source']]['raw'], binding['pointer'])
    if binding.get('date_format'):
        if binding['date_format'] not in {'%Y%m%d', '%Y-%m-%d'} or binding.get('numeric'):
            raise ValueError('unsupported date binding format')
        return datetime.strptime(str(raw), binding['date_format']).date().isoformat()
    if binding.get('numeric'):
        return float(Decimal(str(raw).replace(',', '')) * Decimal(str(binding.get('scale', '1'))))
    return raw


def leaves(value, prefix=''):
    if isinstance(value, dict):
        for key, child in value.items():
            if key != 'source_refs':
                yield from leaves(child, prefix + '/' + str(key).replace('~', '~0').replace('/', '~1'))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from leaves(child, prefix + '/' + str(index))
    else:
        yield prefix, value


def source_refs(snapshot, symbol, dataset, *, fields=None, years=None):
    bindings = snapshot.get('bindings')
    if not bindings:
        return sorted(snapshot['records'][symbol]['source_refs'])
    prefix = f'/records/{symbol}/{dataset}/'
    refs = set()
    for path, binding in bindings.items():
        if not path.startswith(prefix):
            continue
        parts = path[len(prefix):].split('/')
        if fields is not None and parts[-1] not in fields:
            continue
        if years is not None and parts[0] not in years:
            continue
        refs.add(binding['source'])
    return sorted(refs)


def validate(snapshot, *, allow_synthetic=False):
    price_days = snapshot.get('price_days', 60)
    catalog(price_days)
    if snapshot.get('kind') != 'real_frozen' and not (allow_synthetic and snapshot.get('kind') == 'synthetic_test_only'):
        raise ValueError('real_frozen required; synthetic data cannot produce live results')
    if snapshot.get('schema_version') != 1 or snapshot.get('symbols') != SYMBOLS:
        raise ValueError('snapshot symbols/schema differ from preregistered experiment')
    if snapshot.get('as_of') != '2026-12-09' or snapshot.get('adjustment') != 'qfq':
        raise ValueError('unexpected cutoff or adjustment convention')
    if snapshot.get('currency') != 'CNY' or snapshot.get('amount_unit') != 'yuan':
        raise ValueError('amounts must be CNY yuan')
    sources = snapshot.get('sources', {})
    problems = []
    calendars = []
    for symbol in SYMBOLS:
        record = snapshot.get('records', {}).get(symbol, {})
        if not record.get('source_refs') or not set(record['source_refs']) <= sources.keys():
            problems.append(f'{symbol}: source references missing')
        for year in ['2023', '2024', '2025']:
            for key in ['revenue', 'net_profit', 'operating_cashflow', 'assets', 'liabilities']:
                number = record.get('financials', {}).get(year, {}).get(key)
                if type(number) not in (int, float) or not math.isfinite(number):
                    problems.append(f'{symbol}/{year}/{key}: missing finite value')
        market = record.get('market', {})
        for key in ['close', 'market_cap']:
            if type(market.get(key)) not in (int, float) or not math.isfinite(market[key]) or market[key] <= 0:
                problems.append(f'{symbol}/market/{key}: invalid')
        prices = record.get('prices', [])
        dates = [row.get('date') for row in prices]
        if len(dates) != price_days or any(not isinstance(d, str) for d in dates) or dates != sorted(set(dates)):
            problems.append(f'{symbol}: exactly {price_days} unique ordered trading dates required')
        else:
            try:
                if any(date.fromisoformat(d) > date(2026, 12, 9) for d in dates) or market.get('date') != dates[-1]:
                    problems.append(f'{symbol}: market/prices cutoff mismatch')
            except ValueError:
                problems.append(f'{symbol}: invalid trading date')
        if any(type(row.get('close')) not in (int, float) or not math.isfinite(row['close']) or row['close'] <= 0 for row in prices):
            problems.append(f'{symbol}: invalid adjusted close')
        calendars.append(dates)
    if any(calendar != calendars[0] for calendar in calendars):
        problems.append('all symbols must share the same trading dates')
    for ref, source in sources.items():
        try:
            if not source['provider'] or not source['tool'] or datetime.fromisoformat(source['fetched_at']).tzinfo is None:
                raise ValueError()
            encoded(source['raw'])
        except (KeyError, TypeError, ValueError):
            problems.append(f'{ref}: invalid source metadata')
    if snapshot.get('kind') == 'real_frozen':
        bindings = snapshot.get('bindings', {})
        for path, value in leaves(snapshot.get('records', {}), '/records'):
            binding = bindings.get(path)
            try:
                if not binding or binding['source'] not in snapshot['records'][path.split('/')[2]]['source_refs']:
                    raise ValueError()
                raw = pointer(sources[binding['source']]['raw'], binding['pointer'])
                if type(value) in (int, float):
                    actual = Decimal(str(raw).replace(',', '')) * Decimal(str(binding.get('scale', '1')))
                    if not actual.is_finite() or abs(actual - Decimal(str(value))) > max(Decimal('0.000001'), abs(actual) * Decimal('1e-12')):
                        raise ValueError()
                elif value != binding_value(sources, binding):
                    raise ValueError()
            except (KeyError, ValueError, TypeError, ArithmeticError, IndexError):
                problems.append(f'{path}: missing or invalid raw cell binding')
    if problems:
        raise ValueError('\n'.join(problems))


def freeze(snapshot, directory, *, allow_synthetic=False):
    validate(snapshot, allow_synthetic=allow_synthetic)
    directory = Path(directory)
    if directory.exists() and any(directory.iterdir()):
        raise ValueError('refusing to overwrite a frozen dataset')
    from .evaluation import expected
    definitions = catalog(snapshot.get('price_days', 60))
    documents = {'snapshot.json': snapshot, 'tasks.json': definitions, 'answers.json': expected(snapshot, definitions)}
    for name, value in documents.items():
        write_json(directory / name, value)
    manifest = {'schema_version': 1, 'kind': snapshot['kind'], 'files': {name: digest(value) for name, value in documents.items()}}
    write_json(directory / 'manifest.json', manifest)
    return manifest


def load(directory, *, live=False):
    directory = Path(directory)
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    if set(manifest['files']) != {'snapshot.json', 'tasks.json', 'answers.json'}:
        raise ValueError('invalid dataset manifest')
    values = {}
    for name, expected_hash in manifest['files'].items():
        value = json.loads((directory / name).read_text(encoding='utf-8'))
        if digest(value) != expected_hash:
            raise ValueError('dataset integrity hash mismatch: ' + name)
        values[name] = value
    validate(values['snapshot.json'], allow_synthetic=not live)
    definitions = catalog(values['snapshot.json'].get('price_days', 60))
    if values['tasks.json'] != definitions:
        raise ValueError('task definitions changed; create a new dataset')
    from .evaluation import expected
    if values['answers.json'] != expected(values['snapshot.json'], definitions):
        raise ValueError('gold answers mismatch independent oracle')
    return values, manifest
