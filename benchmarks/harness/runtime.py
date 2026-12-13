"""Opt-in application-entry execution. No production configuration or schema changes."""
import asyncio
from dataclasses import replace
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import json
import os
import re
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from .dataset import digest
from .evaluation import grade
from .ledger import BudgetStop
from .tasks import prompt, answer_schema
from .tools import SnapshotTools


class ModelStopped(RuntimeError):
    """A sanitized failure; the shared gateway owns bounded physical retries."""
    def __init__(self, category, usage=None, *, retryable=False, status_code=None):
        super().__init__(category)
        self.category, self.usage = category, usage
        self.retryable = retryable
        self.status_code = status_code if retryable else None


def project_request(request):
    """Archive older program bodies in model input only; receipts/checkpoints stay intact."""
    messages = deepcopy(request.messages)
    completed = {m.get('tool_call_id') for m in messages if m.get('role') == 'tool'}
    programs = [c for m in messages for c in m.get('tool_calls', []) if c.get('name') == 'execute_code']
    for call in programs[:-1]:
        code = call.get('arguments', {}).get('code', '')
        if call.get('id') in completed and isinstance(code, str) and len(code) > 512:
            call['arguments']['code'] = '/* Executed program archived; sha256:' + digest(code) + '; result follows. */'
    return request.override(messages=messages)


def model_failure_category(error):
    status = getattr(error, 'status_code', None)
    if status in {401, 403}:
        return 'model_access_denied'
    if status in {400, 404, 422}:
        return 'model_request_invalid'
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
        return 'model_timeout'
    if isinstance(error, ValueError):
        return 'model_response_invalid'
    return 'model_api_error'


def stops_batch(result, usage):
    return result['failure'] in {'harness_error', 'model_access_denied', 'model_request_invalid'} or (
        result['failure'] == 'budget_or_call_limit' and usage['model_calls'] == 0)


def validate_prices(prices):
    for name in ['input_cny_per_mtok', 'output_cny_per_mtok']:
        value = Decimal(str(prices.get(name, 0)))
        if not value.is_finite() or value <= 0:
            raise ValueError('verified positive input and output CNY prices are required')
    if not prices.get('model') or not prices.get('source') or not prices.get('verified_by'):
        raise ValueError('model, tariff source and verified_by are required; no guessed tariffs')
    if datetime.fromisoformat(prices.get('verified_at', '')).tzinfo is None:
        raise ValueError('verified_at must include timezone')
    return prices


def require_isolated_environment():
    database = os.getenv('POSTGRES_DB', '')
    if not database.startswith('harness_bench_') or not database.endswith('_s1_test'):
        raise ValueError('isolated database must be named harness_bench_*_s1_test')
    if os.getenv('POSTGRES_USER') != 'harness' or os.getenv('FMA_S4_SANDBOX') != '1':
        raise ValueError('isolated harness Docker stack required')


class MeteredModel:
    def __init__(self, backend, book, run_id):
        self.backend, self.book, self.run_id = backend, book, run_id
        self.failure = None
        self.allow_unknown_history = False

    def request_size(self, request):
        return self.backend.request_size(project_request(request))

    async def complete(self, request, context):
        request = project_request(request)
        identity = str(uuid4())
        request = request.override(max_output_tokens=min(request.max_output_tokens, 4096))
        try:
            self.book.reserve(self.run_id, identity, self.request_size(request), request.max_output_tokens,
                              allow_unknown_retry=self.allow_unknown_history)
        except BudgetStop:
            self.failure = 'budget_or_call_limit'
            raise ModelStopped(self.failure, {'input_tokens': 0, 'output_tokens': 0}) from None
        started = monotonic()
        self.book.event(self.run_id, {'type': 'model.request', 'attempt_id': identity,
            'messages': request.messages, 'tools': request.tools, 'system_prompt': request.system_prompt,
            'max_output_tokens': request.max_output_tokens, 'input_bound': self.request_size(request),
            'response_schema': request.response_schema})
        try:
            response = await self.backend.complete(request, context)
        except BaseException as exc:
            usage = getattr(exc, 'usage', None)
            self.failure = model_failure_category(exc)
            if usage is None:
                self.book.unknown(identity)
            else:
                self.book.settle(identity, usage, round((monotonic() - started) * 1000), error=self.failure)
            from finance_multiagent.harness.capabilities.retry_fallback.policy import RetryPolicy
            status = getattr(exc, 'status_code', None)
            request_id = str(getattr(exc, 'request_id', '') or '')
            request_id = request_id if re.fullmatch(r'[A-Za-z0-9_.:-]{1,150}', request_id) else None
            provider_code = getattr(exc, 'code', None)
            provider_code = provider_code if provider_code in {
                'insufficient_quota', 'invalid_api_key', 'model_not_found', 'invalid_request_error'} else None
            stream_started = bool(getattr(exc, 'stream_started', False))
            retryable = RetryPolicy().retryable(exc) and not stream_started and (usage is not None or self.book.cap is None)
            if retryable and usage is None:
                self.allow_unknown_history = True
            self.book.event(self.run_id, {'type': 'model.failed', 'attempt_id': identity, 'category': self.failure,
                'exception_type': type(exc).__name__, 'status_code': status if isinstance(status, int) else None,
                'provider_code': provider_code,
                'request_id': request_id, 'stream_started': stream_started, 'retryable': retryable,
                'elapsed_ms': round((monotonic() - started) * 1000)})
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise ModelStopped(self.failure, usage, retryable=retryable, status_code=status) from None
        if response.usage is None:
            self.book.unknown(identity)
            self.failure = 'model_api_error'
            raise ModelStopped('provider_usage_missing')
        try:
            self.book.settle(identity, response.usage, round((monotonic() - started) * 1000))
        except BudgetStop:
            self.failure = 'budget_or_call_limit'
            raise ModelStopped(self.failure, response.usage) from None
        self.book.event(self.run_id, {'type': 'model.response', 'attempt_id': identity,
                                     'response': response.model_dump(mode='json'),
                                     'provider_metrics': getattr(self.backend, 'metrics', {})})
        self.failure = 'model_output_length_limit' if response.finish_reason == 'length' else None
        return response


def initialize_database():
    require_isolated_environment()
    from finance_multiagent.composition.agents import initialize
    from alembic import command
    from alembic.config import Config
    initialize()
    command.upgrade(Config('alembic.ini'), 'head')
    from finance_multiagent.infrastructure.persistence.session import session_factory
    return session_factory()


def create_owner(factory, task, profile):
    from sqlalchemy import text
    from finance_multiagent.application.accounts.auth import actor_id
    from finance_multiagent.application.research import admission, root_state
    from finance_multiagent.application.research.contracts.model import empty_contract
    from finance_multiagent.shared.ids import encode_id
    user, workspace = uuid4(), uuid4()
    with factory() as session:
        session.execute(text("INSERT INTO users(id,email,display_name,password_hash) VALUES (:id,:email,'Harness benchmark','disabled')"),
                        {'id': user, 'email': f'{user}@benchmark.invalid'})
        session.execute(text('INSERT INTO workspaces(id,name,owner_id) VALUES (:id,:name,:owner)'),
                        {'id': workspace, 'name': f'benchmark-{workspace}', 'owner': user})
        marker = actor_id.set(user)
        try:
            plan = admission.admit(session, {'workspace_id': encode_id('ws', workspace), 'objective': task['instruction']},
                classify=lambda _: {'intent': 'research', 'scope': {}, 'completion': 'benchmark structured answer',
                                    'dynamic': False, 'programmatic': False, 'missing': [], 'reason': 'fixed experiment'})
            plan.root_spec = {**plan.root_spec, 'harness_profile': profile.to_dict()}
            plan.orchestration = {**plan.orchestration, 'research_contract': {
                **empty_contract(), 'initialized': True, 'status': 'ready', 'processed_sources': ['request']}}
            owner = root_state.claim(session, plan.id)
            if owner is None:
                raise ValueError('isolated plan could not be claimed')
            session.commit()
            return owner, workspace, plan.id
        finally:
            actor_id.reset(marker)


def classify_error(exc):
    labels = str(getattr(exc, 'code', '')) + ' ' + str(getattr(exc, 'message', ''))
    if 'context' in labels:
        return 'context_limit'
    if any(word in labels for word in ['budget', 'quota', 'call_limit']):
        return 'budget_or_call_limit'
    if 'sandbox' in labels:
        return 'ptc_code_or_sandbox'
    if 'invalid_argument' in labels or 'permission' in labels:
        return 'tool_selection_or_arguments'
    return 'harness_error'


def parse_answer(answer):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result

    value = json.loads(answer, object_pairs_hook=unique_object)
    # Also rejects exponent overflow (1e999), not just literal NaN/Infinity.
    json.dumps(value, allow_nan=False)
    return value


def execute_run(factory, snapshot, task, item, book, *, model=None):
    """Single run through application.run_agent; tests may inject a scripted provider."""
    from finance_multiagent.application import runtime as app
    from finance_multiagent.agents.profiles import main_profile
    from finance_multiagent.application.operations.model_budget import ModelBudget
    from finance_multiagent.application.research.root_worker import _heartbeat
    from finance_multiagent.application.research import root_state
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.infrastructure.persistence.checkpoints import SqlCheckpointStore
    from .providers import configured_model
    from .sandbox import FrozenProgramRuntime
    from .unpriced_budget import UnpricedModelBudget

    profile = main_profile().model_copy(update={'planning': 'off', 'delegate': False, 'ptc': item['mode'] == 'ptc',
                                               'child_ptc': False, 'skills': False, 'memory': 'off'})
    native = model or configured_model()
    owner, workspace, plan_id = create_owner(factory, task, profile)
    tools = SnapshotTools(snapshot, book, item['run_id'], mode=item['mode'])
    done, stopped = Event(), Event()
    started = monotonic()
    def stop():
        return stopped.is_set() or monotonic() - started >= 600
    program_completion = item['mode'] == 'ptc' and os.getenv('FMA_BENCH_PROGRAM_COMPLETION') == '1'
    research_sdk = program_completion and os.getenv('FMA_BENCH_RESEARCH_SDK') == '1'
    program = FrozenProgramRuntime(owner, tools, app.sandbox(), stop, book, item['run_id'],
                                   research_task=task if research_sdk else None)
    previous = app.dependencies()
    # The benchmark only substitutes the allowed tool adapter, never the engine or Docker runner.
    app.configure(replace(previous, program_runtime=lambda _: program))
    measured = MeteredModel(native, book, item['run_id'])
    marker = ROOT_OWNER.set(owner)
    heartbeat = Thread(target=_heartbeat, args=(owner, done, stopped), daemon=True)
    heartbeat.start()
    result = {'success': False, 'failure': None, 'answer': None, 'checkpoint': None,
              'plan_id': str(plan_id), 'workspace_id': str(workspace), 'errors': []}
    try:
        if program_completion and os.getenv('FMA_BENCH_PREPARE_JS') == '1':
            program.prepare()
        answer, _, checkpoint = app.run_agent(mode='task', tools=tools.adapters(), checkpoint_thread=f'benchmark:{plan_id}',
            user_text=prompt(task, item['mode'], snapshot['as_of'], program_completion=program_completion, research_sdk=research_sdk),
            preload_tools=('snapshot_read', 'calculate') if research_sdk else (),
            on_token=lambda *_: None, should_stop=stop,
            model=measured, saver=SqlCheckpointStore(factory.kw['bind']),
            budget=(ModelBudget if book.cap is not None else UnpricedModelBudget)(workspace, 'leader', plan_id=plan_id),
            prompt='Execute the frozen-data task using the permitted method. Final answer must be the requested JSON, not a claim of completion.',
            profile=profile, output_schema=answer_schema(task), program_completion=program_completion)
        result.update(answer=answer, checkpoint=checkpoint)
        try:
            result['parsed_answer'] = parse_answer(answer)
        except (TypeError, ValueError):
            result.update(failure='answer_incorrect', errors=['final answer is not strict JSON'])
        if item['mode'] == 'ptc' and not program.used:
            result.update(failure='tool_selection_or_arguments', errors=['PTC arm did not execute a program'])
        with factory() as session:
            root_state.finish(session, owner, {'summary': 'benchmark completed; quality evaluated independently'}, checkpoint=checkpoint)
            session.commit()
    except BaseException as exc:
        import traceback
        cause = exc
        diagnostics = []
        while cause is not None:
            diagnostics.append({'type': type(cause).__name__, 'code': getattr(cause, 'code', None),
                                'frames': [f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in traceback.extract_tb(cause.__traceback__)]})
            cause = cause.__cause__
        result['diagnostics'] = diagnostics
        result.update(failure='task_timeout' if monotonic() - started >= 600 else measured.failure or classify_error(exc),
                      errors=[getattr(exc, 'code', type(exc).__name__)])
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            result['failure'] = 'harness_error'
            stopped.set()
        try:
            with factory() as session:
                root_state.fail(session, owner, result['failure'])
                session.commit()
        except Exception:
            result['errors'].append('root_finalization_failed')
    finally:
        try:
            program.cleanup()
        except Exception:
            result.update(failure='harness_error', errors=[*result['errors'], 'sandbox_cleanup_unconfirmed'])
        result['elapsed_ms'] = round((monotonic() - started) * 1000)
        stopped.set()
        done.set()
        heartbeat.join(timeout=10)
        ROOT_OWNER.reset(marker)
        app.configure(previous)
    result['ptc_used'] = program.used
    result['observed_refs'] = sorted(tools.observed_refs)
    result['reads'] = tools.reads
    return result
