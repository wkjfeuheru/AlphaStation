"""Reviewed Iwencai catalog and conservative, source-addressable result adaptation."""
import json
from pathlib import Path

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.serialization import digest
from finance_multiagent.application.sources.observations import QueryResult
from finance_multiagent.application.sources.observations import _row
from finance_multiagent.application.sources.observations import _text
from finance_multiagent.application.sources.observations import _time
from finance_multiagent.application.sources.observations import MAX_ITEMS

TOOLS = {item['name']: item for item in json.loads(Path(__file__).with_name('iwencai_tools.json').read_text(encoding='utf-8'))}
RETIRED_SOURCES = frozenset({'fuyao', 'financekb', 'financekb-market', 'financekb-fundamentals', 'financekb-macro', 'financekb-news'})


def require_active(source):
    if source in RETIRED_SOURCES:
        raise DomainError('capability_unavailable', '该数据连接器已退出使用，请重新规划并选择问财工具')


def validate_catalog(listed):
    if len(listed) != len(TOOLS) or {item.get("name") for item in listed} != set(TOOLS):
        raise DomainError("contract_violation", "问财工具清单必须与已登记的 25 个工具一致")


def validate_call(definitions, discovered_tools, name, params):
    from jsonschema import validate, ValidationError
    schema = next((item["inputSchema"] for item in definitions if item["name"] == name), None)
    if schema is None:
        raise DomainError("unknown_tool", "问财工具未注册")
    approved = next((item.get("input_schema") for item in discovered_tools or []
                     if item.get("name") == name), None)
    if schema != approved:
        raise DomainError("contract_violation", "问财工具参数契约发生变化，请重新发现并核验来源授权")
    try:
        validate(params, schema)
    except ValidationError as exc:
        raise DomainError("invalid_argument", "问财工具参数不符合契约") from exc


def check_response(raw):
    if not isinstance(raw, dict):
        raise DomainError('contract_violation', '问财结果必须为对象')
    status = raw.get('_http_status', 200)
    code = raw.get('code', raw.get('status_code'))
    if status in (401, 403) or code in (401, 403, '401', '403'):
        raise DomainError('permission_denied', '问财认证或权限不足')
    if status == 402 or code in (402, '402', 'quota_exceeded', 'insufficient_quota'):
        raise DomainError('quota_exceeded', '问财额度不足')
    if status == 429 or code in (429, '429'):
        raise DomainError('rate_limited', '问财限流', retryable=True)
    if type(status) is not int or status < 200 or status >= 300:
        raise DomainError('upstream_unavailable', '问财服务返回错误', retryable=type(status) is int and status >= 500)
    if raw.get('success') is False or raw.get('error') or code not in (None, 0, '0', 200, '200'):
        raise DomainError('upstream_unavailable', '问财业务请求失败', {'tool_error': True})


def result_rows(raw, *, search):
    # No recursive guessing: unknown upstream envelopes are a contract failure.
    candidates = [('data',)] if search else [('datas',), ('data', 'datas')]
    for keys in candidates:
        value = raw
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        if isinstance(value, list):
            if len(value) > MAX_ITEMS:
                raise DomainError('payload_too_large', '请缩小问财查询或分批获取')
            if any(not isinstance(row, dict) for row in value):
                break
            return value, '/' + '/'.join(keys)
    raise DomainError('contract_violation', '问财结果结构未登记，需核验后适配')


def pointer_part(key):
    return str(key).replace('~', '~0').replace('/', '~1')


def resolve_pointer(raw, pointer):
    if not isinstance(pointer, str) or not pointer.startswith('/'):
        raise DomainError('provenance_incomplete', '证据定位无效')
    try:
        value = raw
        for part in pointer[1:].split('/'):
            part = part.replace('~1', '/').replace('~0', '~')
            value = value[int(part)] if isinstance(value, list) else value[part]
        return value
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise DomainError('provenance_incomplete', '证据路径不存在') from exc


def normalize_result(source, tool, raw):
    if source != 'iwencai' or tool not in TOOLS:
        raise DomainError('contract_violation', '问财工具未登记')
    check_response(raw)
    search = tool.startswith('search_')
    rows, path = result_rows(raw, search=search)
    from . import financial_facts
    cols = financial_facts.columns(raw)
    items = []
    for index, row in enumerate(rows):
        pointer = f'{path}/{index}'
        item = _row(tool, row, index)
        item['locator']['json_pointer'] = pointer
        if tool in financial_facts.TOOLS:
            item['financial_facts'] = financial_facts.cells(row, cols, pointer)
        item['field_paths'] = {key: pointer + '/' + pointer_part(key) for key in row}
        if search:
            excerpt = _text(row.get('summary') or row.get('snippet'), 4000)
            url = _text(row.get('url'), 2000)
            item.update(kind='document', excerpt=excerpt, title=_text(row.get('title')),
                        origin=_text(row.get('source')), published_at=_time(row, 'published_at', 'publish_time', 'date'),
                        content_hash=digest(excerpt or ''), row_hash=digest(row), normalized_fact=None)
            if url and url.startswith(('https://', 'http://')):
                item['locator']['url'] = url
            item['missing'] += [key for key, value in [('excerpt', excerpt), ('origin', item['origin'])] if not value]
        items.append(item)
    return QueryResult('ok' if items else 'empty', None, items,
                       {'trace_id': _text(raw.get('trace_id'), 100), 'attribution': _text(raw.get('_attribution')),
                        'upstream_cache': 'unverified', 'coverage': 'unverified'})


def capture(tool, raw, retention):
    result = normalize_result('iwencai', tool, raw)
    if retention == 'excerpt':
        if not tool.startswith('search_'):
            raise DomainError('contract_violation', '结构化查询需要响应留存授权')
        # Retain only the search fields used by evidence; discard any other upstream content.
        raw = {'data': [{key: row[key] for key in ('title', 'url', 'summary', 'snippet', 'source',
                         'published_at', 'publish_time', 'date', 'source_version', 'known_at') if key in row}
                        for row in raw['data']],
               **{key: raw[key] for key in ('trace_id', '_attribution') if key in raw}}
        result = normalize_result('iwencai', tool, raw)
    return raw, result
