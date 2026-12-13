"""Prepare/capture, execute and report the preregistered experiment."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sys

from . import capture, dataset, evaluation, report, tasks
from .ledger import ExperimentLedger
from finance_multiagent.harness.ports.sandbox import MAX_INFLIGHT


@contextmanager
def exclusive(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / '.runner.lock').open('a+b') as lock:
        if lock.tell() == 0:
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError('another benchmark runner owns this experiment') from None
        try:
            yield
        finally:
            lock.seek(0)
            if os.name == 'nt':
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


def code_fingerprint():
    root = Path(__file__).resolve().parents[2]
    files = [*root.joinpath('benchmarks/harness').glob('*.py'), *root.joinpath('src/finance_multiagent').rglob('*.py')]
    return dataset.digest({str(p.relative_to(root)).replace('\\', '/'): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)})


def prepare(args):
    output = Path(args.output).resolve()
    if args.requests_template:
        dataset.write_json(output / 'capture-requests.json', capture.default_requests())
        return {'status': 'template_created', 'requests': str(output / 'capture-requests.json')}
    if args.input:
        manifest = dataset.freeze(json.loads(Path(args.input).read_text(encoding='utf-8')), output)
        return {'status': 'frozen', 'manifest': manifest}
    if args.requests:
        from finance_multiagent.infrastructure.mcp.iwencai import IwencaiMcpClient
        endpoint = os.getenv('FMA_IWENCAI_MCP_URL', '')
        token = os.getenv('FMA_IWENCAI_MCP_TOKEN', '')
        if not endpoint or not token:
            raise ValueError('configured authorized Iwencai MCP URL/token required; credentials stay in environment')
        requests = json.loads(Path(args.requests).read_text(encoding='utf-8'))
        with IwencaiMcpClient(endpoint, token, timeout=40, total_timeout=45) as client:
            sources = capture.collect(client, requests, output / 'capture')
    elif (output / 'capture/sources.json').is_file():
        sources = json.loads((output / 'capture/sources.json').read_text(encoding='utf-8'))
    else:
        raise ValueError('provide --input or --requests, or an existing capture directory')
    if not args.bindings:
        dataset.write_json(output / 'preparation-status.json', {'status': 'needs_bindings',
            'reason': 'captured raw responses require explicit field/unit mapping; no values inferred'})
        return {'status': 'needs_bindings', 'capture': str(output / 'capture')}
    snapshot = capture.bind_sources(sources, json.loads(Path(args.bindings).read_text(encoding='utf-8')))
    return {'status': 'frozen', 'manifest': dataset.freeze(snapshot, output / 'frozen')}


def run(args):
    from . import runtime
    values, manifest = dataset.load(args.dataset, live=True)
    prices = runtime.validate_prices(json.loads(Path(args.prices).read_text(encoding='utf-8'))) if args.prices else None
    if prices is None and not args.no_cost_budget:
        raise ValueError('provide verified --prices or explicitly choose --no-cost-budget')
    model_name = os.getenv('MODEL_STANDARD')
    if not model_name or (prices and prices['model'] != model_name) or not os.getenv('MODEL_KEY') or not os.getenv('MODEL_URL'):
        raise ValueError('configured model must exactly match verified pricing; no fallback')
    runtime.require_isolated_environment()
    output = Path(args.output).resolve()
    with exclusive(output):
        book = ExperimentLedger(output / 'experiment.sqlite', cap=None if args.no_cost_budget else args.budget,
                                input_price=prices['input_cny_per_mtok'] if prices else None,
                                output_price=prices['output_cny_per_mtok'] if prices else None)
        from finance_multiagent.application import runtime as app
        from finance_multiagent.composition.agents import initialize
        from .tools import SnapshotTools
        from .providers import settings
        initialize()
        images = app.sandbox().images()
        if 'javascript' not in images:
            raise ValueError('isolated Docker JavaScript sandbox unavailable')
        frozen = {'dataset': dataset.digest(manifest), 'code': code_fingerprint(), 'prices': prices,
                  'model': model_name, 'endpoint_hash': hashlib.sha256(os.environ['MODEL_URL'].encode()).hexdigest(),
                  'cost_budget_enabled': not args.no_cost_budget,
                  'price_days': values['snapshot.json'].get('price_days', 60),
                  'unknown_usage_policy': 'retain_bound; transient_pre_stream_retries_max_3_without_cost_cap',
                  'optimization_version': 'v6-research-sdk',
                  'ptc_max_inflight': MAX_INFLIGHT,
                  'schedule': tasks.schedule(args.repeats), 'sandbox_images': images,
                  'tools': SnapshotTools(values['snapshot.json'], book, '').manifest(),
                  'limits': {'model_calls': 40, 'business_calls': 60, 'tokens': 120000, 'seconds': 600, 'max_output_tokens': 4096},
                  'database': os.environ['POSTGRES_DB'], 'profile': {'planning': 'off', 'delegate': False, 'skills': False, 'memory': 'off'},
                  'sampling': {'temperature': 0, 'seed': None}, 'scope': 'real_model_frozen_data'}
        frozen['provider_options'] = settings()
        frozen['program_completion'] = os.getenv('FMA_BENCH_PROGRAM_COMPLETION') == '1'
        frozen['research_sdk'] = os.getenv('FMA_BENCH_RESEARCH_SDK') == '1'
        frozen['prepare_js'] = os.getenv('FMA_BENCH_PREPARE_JS') == '1'
        if frozen['research_sdk'] and not frozen['program_completion']:
            raise ValueError('research SDK evaluation requires structured program delivery')
        frozen['preload_tools'] = {'direct': [], 'ptc': ['snapshot_read','calculate'] if frozen['research_sdk'] else []}
        book.bind(frozen)
        dataset.write_json(output / 'experiment.json', frozen)
        os.environ['FMA_RESEARCH_BUDGET_CONFIG'] = json.dumps({'tokens': {'limit': 120000}, 'tool_calls': {'limit': 200},
            'execution_ms': {'limit': 600000}, 'recoveries': {'limit': 3},
            'cost_cny': {'limit': float(args.budget) if not args.no_cost_budget else 0}})
        if prices:
            os.environ['MODEL_PRICE_STANDARD'] = str(max(float(prices['input_cny_per_mtok']), float(prices['output_cny_per_mtok'])))
        os.environ['FMA_MODEL_FALLBACK_TIERS'] = ''
        factory = runtime.initialize_database()
        by_id = {t['id']: t for t in values['tasks.json']}
        stop_reason = None
        try:
            for item in frozen['schedule']:
                if book.spending()['halt_reason']:
                    stop_reason = book.spending()['halt_reason']
                    break
                if book.cap is not None and book.spending()['unsettled']:
                    stop_reason = 'unknown_usage_requires_reconciliation'
                    break
                if book.cap is not None and book.spending()['spent_cny'] >= book.cap:
                    stop_reason = 'budget_exhausted'
                    break
                if not book.start(item['run_id'], item):
                    continue
                task = by_id[item['task']]
                result = runtime.execute_run(factory, values['snapshot.json'], task, item, book)
                if not result['failure']:
                    result.update(evaluation.grade(task, result.get('parsed_answer'), values['answers.json'][task['id']], result['observed_refs']))
                    execution_errors = evaluation.execution_errors(task, values['snapshot.json'], result['reads'])
                    if execution_errors:
                        result.update(success=False, failure='incomplete_or_missing_evidence', errors=result['errors'] + execution_errors)
                book.finish(item['run_id'], result)
                print(json.dumps({'run_id': item['run_id'], 'success': result['success'], 'failure': result['failure'],
                                  **book.usage(item['run_id'])}, ensure_ascii=False), flush=True)
                if runtime.stops_batch(result, book.usage(item['run_id'])):
                    stop_reason = result['failure']
                    break
        except BaseException:
            stop_reason = 'runner_interrupted_or_failed'
            raise
        finally:
            dataset.write_json(output / 'status.json', {'stop_reason': stop_reason})
            summary = report.generate(output)
        return {'status': 'completed' if summary['complete'] else 'partial', 'stop_reason': stop_reason, 'output': str(output)}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Frozen-data Direct/PTC benchmark; isolated infrastructure required. Unpriced mode must be explicit.')
    commands = parser.add_subparsers(dest='command', required=True)
    prep = commands.add_parser('prepare', help='capture/validate/freeze actual source data')
    prep.add_argument('--output', required=True)
    prep.add_argument('--input')
    prep.add_argument('--requests')
    prep.add_argument('--bindings')
    prep.add_argument('--requests-template', action='store_true')
    execute = commands.add_parser('run', help='run six paired tasks with an optional monetary cap')
    execute.add_argument('--repeats', type=int, choices=(1, 3), default=1,
                         help='runs per task and mode, default 1 (12 runs), legacy 3 (36 runs)')
    execute.add_argument('--dataset', required=True)
    execute.add_argument('--prices')
    execute.add_argument('--output', required=True)
    execute.add_argument('--budget', default='30')
    execute.add_argument('--no-cost-budget', action='store_true', help='disable the monetary cap; absent tariffs produce null cost, never zero')
    summary = commands.add_parser('report', help='regenerate reports without model calls')
    summary.add_argument('--output', required=True)
    args = parser.parse_args(argv)
    try:
        result = prepare(args) if args.command == 'prepare' else run(args) if args.command == 'run' else report.generate(args.output)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0 if result.get('status') not in {'needs_bindings', 'partial'} else 2
    except Exception as exc:
        # Never log raw SDK/HTTP errors, which may contain request headers or secrets.
        message = str(exc) if type(exc) is ValueError else getattr(exc, 'code', type(exc).__name__)
        if args.command in {'prepare', 'run'}:
            dataset.write_json(Path(args.output) / 'preflight.json', {'status': 'blocked', 'reason': message})
        print(json.dumps({'status': 'blocked', 'reason': message}, ensure_ascii=False), file=sys.stderr)
        return 2
