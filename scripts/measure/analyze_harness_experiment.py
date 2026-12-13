"""Read-only audit of a completed frozen-data experiment; no model calls."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sqlite3
from statistics import mean, median


def avg(values):
    values = list(values)
    return mean(values) if values else None


def group(rows):
    complete = [r for r in rows if r['tokens'] is not None]
    succeeded = [r for r in rows if r['success']]
    return {
        'runs': len(rows), 'successes': len(succeeded),
        'success_rate': len(succeeded) / len(rows) if rows else None,
        'success_without_api_retry': sum(r['api_failures'] == 0 for r in succeeded),
        'complete_usage_runs': len(complete), 'unknown_usage_runs': len(rows) - len(complete),
        'mean_tokens': avg(r['tokens'] for r in complete),
        'mean_input_tokens': avg(r['input_tokens'] for r in complete),
        'mean_output_tokens': avg(r['output_tokens'] for r in complete),
        'known_token_lower_bound': sum(r['known_tokens'] for r in rows),
        'mean_seconds': avg(r['seconds'] for r in rows),
        'median_seconds': median(r['seconds'] for r in rows) if rows else None,
        'mean_success_seconds': avg(r['seconds'] for r in succeeded),
        'physical_model_calls': sum(r['model_calls'] for r in rows),
        'business_calls': sum(r['business_calls'] for r in rows),
        'logical_business_calls': sum(r['logical_business_calls'] for r in rows),
        'successful_business_calls': sum(r['successful_business_calls'] for r in rows),
        'duplicate_successful_calls': sum(r['duplicate_successful_calls'] for r in rows),
        'search_calls': sum(r['search_calls'] for r in rows),
        'empty_searches': sum(r['empty_searches'] for r in rows),
        'sandbox_programs': sum(r['sandbox_programs'] for r in rows),
        'sandbox_failures': sum(r['sandbox_failures'] for r in rows),
        'api_failed_attempts': sum(r['api_failures'] for r in rows),
        'mean_model_seconds': avg(r['model_seconds'] for r in rows),
        'mean_sandbox_seconds': avg(r['sandbox_seconds'] for r in rows),
        'mean_other_seconds': avg(r['other_seconds'] for r in rows),
        'observed_reasoning_tokens': sum(r['observed_reasoning_tokens'] for r in rows),
        'reasoning_metrics_calls': sum(r['reasoning_metrics_calls'] for r in rows),
        'failure_types': dict(Counter(r['failure_detail'] for r in rows if not r['success'])),
    }


def analyze(directory):
    directory = Path(directory).resolve()
    with sqlite3.connect((directory / 'experiment.sqlite').as_uri() + '?mode=ro', uri=True) as db:
        config = json.loads(db.execute('SELECT value FROM config WHERE id=2').fetchone()[0])
        rows = db.execute('SELECT id,metadata,result,tools FROM runs ORDER BY started').fetchall()
        assert len(rows) == len(config['schedule']) and all(row[2] for row in rows), 'experiment is not complete'
        records = []
        for run_id, metadata, result, tools in rows:
            row = {'run_id': run_id, **json.loads(metadata), **json.loads(result)}
            calls = db.execute('SELECT status,input,output FROM calls WHERE run_id=?', (run_id,)).fetchall()
            events = [json.loads(v) for v, in db.execute('SELECT value FROM events WHERE run_id=? ORDER BY seq', (run_id,))]
            row['input_tokens'] = sum(c[1] or 0 for c in calls)
            row['output_tokens'] = sum(c[2] or 0 for c in calls)
            row['known_tokens'] = row['input_tokens'] + row['output_tokens']
            row['tokens'] = row['known_tokens'] if all(c[0] == 'settled' for c in calls) else None
            row['model_calls'], row['business_calls'] = len(calls), tools
            row['seconds'] = row['elapsed_ms'] / 1000
            row['failure_detail'] = row['failure']
            if row['errors'] == ['final answer is not strict JSON']:
                row['failure_detail'] = 'invalid_json_format'
            responses = [e['response'] for e in events if e['type'] == 'model.response']
            if not row['success'] and responses and responses[-1]['finish_reason'] == 'length':
                row['failure_detail'] = 'model_output_length_limit'
            search_ids = {c['id'] for response in responses for c in response.get('tool_calls', []) if c['name'] == 'tool_search'}
            tool_messages = {m['tool_call_id']: m.get('content') for e in events if e['type'] == 'model.request'
                             for m in e['messages'] if m.get('role') == 'tool'}
            row['search_calls'] = len(search_ids)
            row['empty_searches'] = sum(tool_messages.get(key) == '[]' for key in search_ids)
            reads = [json.dumps([e['tool'], e['arguments']], sort_keys=True, ensure_ascii=False)
                     for e in events if e['type'] == 'business.result']
            row['successful_business_calls'] = len(reads)
            row['logical_business_calls'] = max(tools,
                sum(len(e.get('business_timings', [])) for e in events))
            row['duplicate_successful_calls'] = len(reads) - len(set(reads))
            row['sandbox_programs'] = sum(e['type'] == 'sandbox.started' for e in events)
            row['sandbox_failures'] = sum(e['type'] == 'sandbox.failed' for e in events)
            row['api_failures'] = sum(e['type'] == 'model.failed' for e in events)
            timings = dict(db.execute('SELECT id,duration_ms FROM calls WHERE run_id=?', (run_id,)))
            for event in events:
                if event['type'] == 'model.failed' and timings.get(event['attempt_id']) is None:
                    timings[event['attempt_id']] = event['elapsed_ms']
            row['model_seconds'] = sum(t or 0 for t in timings.values()) / 1000
            row['sandbox_seconds'] = sum(e['elapsed_ms'] for e in events if e['type'] in {'sandbox.finished', 'sandbox.failed'}) / 1000
            row['other_seconds'] = row['seconds'] - row['model_seconds'] - row['sandbox_seconds']
            metrics = [e.get('provider_metrics', {}) for e in events if e['type'] == 'model.response']
            row['observed_reasoning_tokens'] = sum(m.get('reasoning_tokens', 0) for m in metrics)
            row['reasoning_metrics_calls'] = sum('reasoning_tokens' in m for m in metrics)
            records.append(row)
    assert {r['run_id'] for r in records} == {r['run_id'] for r in config['schedule']}
    groups = {mode: group([r for r in records if r['mode'] == mode]) for mode in ['direct', 'ptc']}
    pairs = {}
    for row in records:
        pairs.setdefault((row['task'], row['repeat']), {})[row['mode']] = row
    success_pairs = [p for p in pairs.values() if all(r['success'] for r in p.values())]
    complete_pairs = [p for p in success_pairs if all(r['tokens'] is not None for r in p.values())]
    paired = {'success_pairs': len(success_pairs), 'complete_usage_pairs': len(complete_pairs)}
    for mode in ['direct', 'ptc']:
        paired[mode] = {'mean_tokens': avg(p[mode]['tokens'] for p in complete_pairs),
                        'mean_seconds': avg(p[mode]['seconds'] for p in success_pairs)}
    root = Path(__file__).resolve().parents[2]
    if (directory / 'source-snapshot').is_dir():
        root = directory / 'source-snapshot'
    if (directory / 'evaluation-snapshot').is_dir():
        root = directory / 'evaluation-snapshot'
    manifest = directory / 'source-start.json'
    changed = []
    if manifest.exists():
        before = json.loads(manifest.read_text(encoding='utf-8'))
        for name, fingerprint in before.items():
            path = root / name
            if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != fingerprint:
                changed.append(name)
        current = [*root.joinpath('benchmarks/harness').glob('*.py'), *root.joinpath('src/finance_multiagent').rglob('*.py')]
        changed.extend(sorted({str(p.relative_to(root)).replace('\\', '/') for p in current} - before.keys()))
    report = {'model': config['model'], 'dataset_hash': config['dataset'], 'price_days': config['price_days'],
              'groups': groups, 'paired_success': paired, 'source_files_changed_during_run': changed,
              'tasks': {task: {mode: group([r for r in records if r['task'] == task and r['mode'] == mode])
                               for mode in ['direct', 'ptc']} for task in sorted({r['task'] for r in records})},
              'provider_options': config.get('provider_options'), 'cost_cny': None, 'records': records}
    (directory / 'audited-comparison.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    def number(value):
        return '未知' if value is None else f'{value:,.2f}'
    d, p = groups['direct'], groups['ptc']
    lines = [f'# {config["model"]} 同模型 Direct/PTC 实测', '',
             f'{len(records)} 次任务全部结束。两组使用同一冻结数据，T6 使用 {config["price_days"]} 个交易日价格。', '',
             '| 指标 | Direct | PTC |', '|---|---:|---:|',
             f'| 严格成功率 | {d["successes"]}/{d["runs"]}（{d["success_rate"]:.2%}） | {p["successes"]}/{p["runs"]}（{p["success_rate"]:.2%}） |',
             f'| 无 API 重试的成功数 | {d["success_without_api_retry"]}/{d["runs"]} | {p["success_without_api_retry"]}/{p["runs"]} |',
             f'| 平均 Token（完整 usage） | {number(d["mean_tokens"])} | {number(p["mean_tokens"])} |',
             f'| 完整 usage 样本数 | {d["complete_usage_runs"]}/{d["runs"]} | {p["complete_usage_runs"]}/{p["runs"]} |',
             f'| 已知 Token 下界 | {d["known_token_lower_bound"]:,} | {p["known_token_lower_bound"]:,} |',
             f'| 平均端到端耗时，含失败（秒） | {number(d["mean_seconds"])} | {number(p["mean_seconds"])} |',
             f'| 耗时中位数（秒） | {number(d["median_seconds"])} | {number(p["median_seconds"])} |',
             f'| 成功任务平均耗时（秒） | {number(d["mean_success_seconds"])} | {number(p["mean_success_seconds"])} |', '',
             'Token 为供应商实际输入＋输出 usage。未知 usage 不计零；费用未核验。耗时是完整任务耗时，不是首字延迟。', '',
             f'双方成功 {len(success_pairs)} 对，其中双方 usage 完整 {len(complete_pairs)} 对。',
             f'配对平均 Token：Direct {number(paired["direct"]["mean_tokens"])}，PTC {number(paired["ptc"]["mean_tokens"])}。',
             f'成功配对平均耗时：Direct {number(paired["direct"]["mean_seconds"])} 秒，PTC {number(paired["ptc"]["mean_seconds"])} 秒。', '',
             '## 执行组织指标', '', '| 指标 | Direct | PTC |', '|---|---:|---:|']
    for title, key in [('物理模型请求','physical_model_calls'),('业务调用','business_calls'),
                       ('重复成功业务调用','duplicate_successful_calls'),('工具搜索','search_calls'),
                       ('空搜索结果','empty_searches'),('沙箱程序','sandbox_programs'),
                       ('沙箱失败','sandbox_failures'),('模型失败尝试','api_failed_attempts')]:
        lines.append(f'| {title} | {d[key]} | {p[key]} |')
    lines += ['', '## 分任务成功数', '', '| 任务 | Direct | PTC |', '|---|---:|---:|']
    for task, value in report['tasks'].items():
        lines.append(f'| {task} | {value["direct"]["successes"]}/{value["direct"]["runs"]} | {value["ptc"]["successes"]}/{value["ptc"]["runs"]} |')
    lines += ['', '## 分任务平均端到端耗时（含失败）', '', '| 任务 | Direct 秒 | PTC 秒 |', '|---|---:|---:|']
    for task, value in report['tasks'].items():
        lines.append(f'| {task} | {number(value["direct"]["mean_seconds"])} | {number(value["ptc"]["mean_seconds"])} |')
    pe = report['tasks']['T4']['ptc']
    lines += ['', '## PE 任务的剩余开销', '',
              f'T4 的 {pe["runs"]} 次 PTC 运行共启动 {pe["sandbox_programs"]} 次程序，发生 {pe["sandbox_failures"]} 次沙箱失败、'
              f'{pe["duplicate_successful_calls"]} 次重复业务调用。以上运行全部保留在主统计中。']
    lines += ['', '## 阶段耗时', '', '| 平均秒/任务 | Direct | PTC |', '|---|---:|---:|']
    for title, key in [('模型请求（含已记录失败尝试）', 'mean_model_seconds'),
                       ('沙箱执行区间', 'mean_sandbox_seconds'), ('其余端到端时间', 'mean_other_seconds')]:
        lines.append(f'| {title} | {number(d[key])} | {number(p[key])} |')
    lines += ['', '沙箱耗时包含程序内业务工具调用；其余时间包含 Direct 工具、数据库、检查点及清理等，不能当作纯数据库耗时。',
              f'模型选项：{config.get("provider_options", {})}。思考 Token 是输出 Token 的组成部分，不可重复相加；仅统计有该字段的响应。']
    lines += ['', '## 失败类型', '', json.dumps({m: g['failure_types'] for m, g in groups.items()}, ensure_ascii=False), '',
              '## 范围与局限', '',
              f'- 模型是 {config["model"]}；旧基线为 deepseek-v4.1-flash，不能把跨模型差异归因于优化。',
              f'- 同模型两组采用相同工具、数据与上限；Direct 保持顺序执行，PTC 最多 {config.get("ptc_max_inflight", 4)} 路并发。',
              '- 每次输出上限 4096 Token，任务累计上限 120000 Token，600 秒；不挑选最好一次、不删失败。',
              '- 这是冻结数据的单 Agent 小样本实验，不代表实时数据源或完整多 Agent 性能。',
              '- 组合优化不是逐项消融实验。',
              f'- 执行期间代码文件变化：{changed if changed else "未检测到（对照 source-start.json）"}。', '']
    (directory / 'audited-comparison.md').write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps({k: report[k] for k in ['model', 'groups', 'paired_success', 'source_files_changed_during_run']}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('directory')
    analyze(parser.parse_args().directory)
