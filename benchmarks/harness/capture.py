"""Read-only source capture and explicit, auditable unit/field normalization."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from jsonschema import validate as validate_schema

from .dataset import binding_value, digest, pointer, validate, write_json
from .tasks import SYMBOLS


def default_requests():
    symbols = ','.join(SYMBOLS)
    requests = [{'id': f'annual-{year}', 'tool': 'select_astock', 'arguments': {
        'query': f'{symbols}，{year}年年报营业收入、归属于母公司股东的净利润、经营活动产生的现金流量净额、资产总计、负债合计，数值单位元', 'limit': '100'}}
        for year in [2023, 2024, 2025]]
    requests.append({'id': 'market', 'tool': 'query_market_data', 'arguments': {
        'query': f'{symbols}，2026年12月9日收盘价、总市值，返回日期，市值单位元', 'limit': '100'}})
    requests.extend({'id': 'prices-' + symbol.replace('.', '-'), 'tool': 'query_market_data', 'arguments': {
        'query': f'{symbol}，截至2026年12月9日最近60个交易日的逐日前复权收盘价，返回每个交易日日期及收盘价', 'limit': '100'}} for symbol in SYMBOLS)
    return requests


def collect(client, requests, directory):
    from finance_multiagent.application.sources.iwencai import TOOLS, check_response
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    identities = [r['id'] for r in requests]
    if len(set(identities)) != len(identities) or any(not re.fullmatch(r'[a-zA-Z0-9_-]{1,90}', ident) for ident in identities):
        raise ValueError('unique safe capture ids required')
    manifest = directory / 'requests.json'
    if manifest.exists() and json.loads(manifest.read_text(encoding='utf-8')) != requests:
        raise ValueError('capture requests changed; use a new capture directory')
    write_json(manifest, requests)
    definitions = {row['name']: row['inputSchema'] for row in client.list_tools()}
    sources = {}
    for request in requests:
        name = request['tool']
        if name not in TOOLS or TOOLS[name].get('read_only') is not True or name not in definitions:
            raise ValueError('capture only accepts reviewed, discovered read-only Iwencai tools')
        if set(request['arguments']) - {'query', 'page', 'limit', 'size'}:
            raise ValueError('capture arguments must not contain credentials or transport settings')
        validate_schema(request['arguments'], definitions[name])
        path = directory / (request['id'] + '.json')
        fingerprint = digest({'request': request, 'schema': definitions[name]})
        if path.exists():
            receipt = json.loads(path.read_text(encoding='utf-8'))
            source = receipt['source']
            if receipt['request_hash'] != fingerprint or receipt['source_hash'] != digest(source):
                raise ValueError('capture receipt integrity mismatch')
        else:
            try:
                raw = client.call_tool(name, request['arguments'])
                check_response(raw)
            except Exception as exc:
                write_json(directory / 'capture_failure.json', {'request_id': request['id'],
                    'code': getattr(exc, 'code', type(exc).__name__), 'status': 'blocked'})
                raise
            source = {'provider': 'iwencai', 'tool': name, 'arguments': request['arguments'],
                      'fetched_at': datetime.now(timezone.utc).isoformat(), 'raw': raw,
                      'schema_hash': digest(definitions[name])}
            write_json(path, {'request_hash': fingerprint, 'source_hash': digest(source), 'source': source})
        sources['raw:' + request['id']] = source
    write_json(directory / 'sources.json', sources)
    return sources


def bind_sources(sources, mapping):
    snapshot = {'schema_version': 1, 'kind': 'real_frozen', 'as_of': '2026-12-09', 'adjustment': 'qfq',
                'currency': 'CNY', 'amount_unit': 'yuan', 'symbols': SYMBOLS,
                'records': deepcopy(mapping.get('records', {})), 'sources': sources, 'bindings': mapping.get('bindings', {})}
    if 'price_days' in mapping:
        snapshot['price_days'] = mapping['price_days']
    if not snapshot['bindings']:
        raise ValueError('raw cell bindings required; source envelopes cannot be guessed')
    # Mapping supplies the shape, not financial values. Every leaf is replaced from a source cell.
    for path, binding in snapshot['bindings'].items():
        if not path.startswith('/records/'):
            raise ValueError('binding target must be a record field')
        value = binding_value(sources, binding)
        parent_path, key = path.rsplit('/', 1)
        parent = pointer(snapshot, parent_path)
        if isinstance(parent, list):
            parent[int(key)] = value
        else:
            parent[key.replace('~1', '/').replace('~0', '~')] = value
    validate(snapshot)
    return snapshot
