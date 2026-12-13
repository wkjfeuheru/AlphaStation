"""Read persisted observations, never rerun a model while producing a report."""
import csv
import json
from pathlib import Path
import sqlite3

from .dataset import write_json
from .evaluation import summarize
from .ledger import ExperimentLedger


def open_book(directory):
    path = Path(directory) / 'experiment.sqlite'
    if not path.is_file():
        raise ValueError('experiment.sqlite does not exist; no report to generate')
    with sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True) as db:
        values = json.loads(db.execute('SELECT value FROM config WHERE id=1').fetchone()[0])
    return ExperimentLedger(path, cap=values[0], input_price=values[1], output_price=values[2])


def generate(directory):
    directory = Path(directory).resolve()
    book = open_book(directory)
    rows = book.results()
    with book.transaction() as db:
        config = db.execute('SELECT value FROM config WHERE id=2').fetchone()
    frozen = json.loads(config[0]) if config else {}
    schedule = frozen.get('schedule')
    report = summarize(rows, planned=len(schedule) if schedule else None)
    report['spending'] = {k: str(v) if k.endswith('_cny') and v is not None else v for k, v in book.spending().items()}
    report['scope'] = frozen.get('scope', 'unverified')
    report['price_days'] = frozen.get('price_days', 60) if config else None
    # Experiments before this field was introduced used four calls in flight.
    report['ptc_max_inflight'] = frozen.get('ptc_max_inflight', 4)
    scope_text = ('真实模型＋冻结金融数据，单 Agent；不是实时金融数据源延迟评测。'
                  if report['scope'] == 'real_model_frozen_data' else '未验证来源的执行记录；不能作为真实模型评测结果。')
    report['complete'] = (bool(schedule) and len(rows) == len(schedule)
                          and {r['run_id'] for r in rows} == {item['run_id'] for item in schedule}
                          and all(r.get('elapsed_ms') is not None for r in rows))
    write_json(directory / 'summary.json', report)
    with (directory / 'runs.jsonl').open('w', encoding='utf-8', newline='\n') as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
    with book.transaction() as db:
        events = db.execute('SELECT seq,run_id,value FROM events ORDER BY seq').fetchall()
    with (directory / 'events.jsonl').open('w', encoding='utf-8', newline='\n') as handle:
        for event in events:
            handle.write(json.dumps({'seq': event['seq'], 'run_id': event['run_id'], **json.loads(event['value'])}, ensure_ascii=False) + '\n')
    fields = ['run_id', 'task', 'repeat', 'mode', 'success', 'failure', 'tokens', 'known_tokens', 'input_tokens', 'output_tokens',
              'elapsed_ms', 'model_calls', 'business_calls', 'cost_cny', 'usage_unknown', 'ptc_used']
    with (directory / 'runs.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    lines = ['# Harness 对照评测', '', scope_text, f'T6 价格窗口：{report["price_days"]} 个交易日。',
             f'计划 {report["planned"]} 次，已启动 {len(rows)} 次，未启动 {report["not_started"]} 次。', '',
             '| 组别 | 成功/启动 | 已知 Token 均值 | 耗时均值 ms | 耗时中位数 ms | 用量不完整次数 |',
             '|---|---:|---:|---:|---:|---:|']
    for mode, value in report['groups'].items():
        lines.append(f'| {mode} | {value["successes"]}/{value["started"]} | {value["known_tokens_mean"]} | '
                     f'{value["mean_ms"]} | {value["median_ms"]} | {value["unknown_usage_runs"]} |')
    paired = report['paired_success']
    lines += ['', f'双方成功配对 {paired["count"]} 对；用量完整 {paired["known_usage_pairs"]} 对。',
              f'配对平均节省 Token：{paired["mean_tokens_saved"]}；平均缩短耗时 ms：{paired["mean_ms_saved"]}。负数表示 PTC 开销更高。',
              '', (f'已知费用 {report["spending"]["spent_cny"]} 元；未结算预留 {report["spending"]["held_cny"]} 元。'
                   if book.priced else '费用未知：未提供核验价格，未设置人民币预算；未知费用不计为零。'),
              '', f'Direct 保留当前顺序工具执行，PTC 使用原沙箱最多 {report["ptc_max_inflight"]} 路并发；差异包含执行方式、模型轮次与沙箱开销。',
              '失败运行和未知用量完整保留；未知用量不能记为零；小样本不作统计显著性结论。', '', '## 分任务结果', '']
    for task, modes in report['tasks'].items():
        lines.append(f'- {task}: ' + '; '.join(f'{mode} {v["successes"]}/{v["started"]}, known token mean={v["known_tokens_mean"]}, mean ms={v["mean_ms"]}' for mode, v in modes.items()))
    lines += ['', '## 失败类型', '', json.dumps({m: v['failures'] for m, v in report['groups'].items()}, ensure_ascii=False),
              '', '## 简历事实表述', '',
              ('在冻结金融数据上进行单 Agent Direct/PTC 对照，' if report['scope'] == 'real_model_frozen_data' else '未验证来源记录，不用于简历效果声明；') + f'已启动 {len(rows)} 次任务，'
              f'Direct 成功 {report["groups"]["direct"]["successes"]}/{report["groups"]["direct"]["started"]}，'
              f'PTC 成功 {report["groups"]["ptc"]["successes"]}/{report["groups"]["ptc"]["started"]}；'
              f'双方成功且用量完整的配对共 {paired["known_usage_pairs"]} 对，平均 Token 差值 {paired["mean_tokens_saved"]}。']
    (directory / 'report.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return report
