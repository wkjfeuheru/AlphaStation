"""Summarize numeric provider telemetry only; never read or expose reasoning text."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import sqlite3
from statistics import mean


def analyze(directory):
    directory = Path(directory).resolve()
    groups = defaultdict(list)
    with sqlite3.connect((directory / 'experiment.sqlite').as_uri() + '?mode=ro', uri=True) as db:
        for run_id, metadata in db.execute('SELECT id,metadata FROM runs'):
            mode = json.loads(metadata)['mode']
            durations = dict(db.execute('SELECT id,duration_ms FROM calls WHERE run_id=?', (run_id,)))
            for value, in db.execute('SELECT value FROM events WHERE run_id=?', (run_id,)):
                event = json.loads(value)
                if event['type'] != 'model.response':
                    continue
                metrics = event.get('provider_metrics', {})
                names = [c['name'] for c in event['response']['tool_calls']]
                phase = 'program_generation' if 'execute_code' in names else 'final_result' if not names else 'other_tool_calls'
                usage = event['response']['usage']
                row = {'run_id': run_id, 'attempt_id': event['attempt_id'],
                       'phase': phase, 'duration_ms': durations[event['attempt_id']],
                       'input_tokens': usage['input_tokens'], 'output_tokens': usage['output_tokens'], **metrics}
                # This is a stream arrival interval, not exclusive server compute time.
                if 'first_reasoning_ms' in metrics and 'first_output_ms' in metrics:
                    row['reasoning_to_output_ms'] = metrics['first_output_ms'] - metrics['first_reasoning_ms']
                groups[mode].append(row)
    report = {}
    for mode, rows in groups.items():
        report[mode] = {'response_count': len(rows), 'phases': {}}
        for phase in sorted({r['phase'] for r in rows}):
            selected = [r for r in rows if r['phase'] == phase]
            report[mode]['phases'][phase] = {'responses': len(selected),
                'total_seconds': sum(r['duration_ms'] for r in selected) / 1000,
                'output_tokens': sum(r['output_tokens'] for r in selected),
                'observed_reasoning_tokens': sum(r.get('reasoning_tokens', 0) for r in selected)}
        for key in ['first_chunk_ms', 'first_reasoning_ms', 'first_output_ms', 'reasoning_to_output_ms']:
            values = [r[key] for r in rows if key in r]
            report[mode][key] = {'observations': len(values), 'mean_ms': mean(values) if values else None}
    payload = {'groups': report, 'responses': dict(groups),
               'limitations': 'Successful parsed responses only. Reasoning tokens are already included in output tokens. Stream intervals include transport and are not exclusive server compute time.'}
    (directory / 'provider-timing.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('directory')
    analyze(parser.parse_args().directory)
