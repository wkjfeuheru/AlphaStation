"""Benchmark tool adapter to the existing Docker broker and shared tool gateway.

Only the two frozen-data tools are permitted. No filesystem or gold-answer mounts.
The production financial-source authorization catalog is deliberately not changed.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
import json
import re
from threading import Lock
from time import monotonic, time
from uuid import uuid4

from finance_multiagent.harness.core.contracts import ToolCall
from finance_multiagent.harness.capabilities.ptc.delivery import ResearchCapture
from finance_multiagent.harness.ports.sandbox import MAX_INFLIGHT
from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
from finance_multiagent.harness.runtime.programs import ProgramSnapshot, drive
from finance_multiagent.shared.errors import DomainError

from .dataset import digest
from .tools import call_origin


class FrozenProgramRuntime:
    def __init__(self, owner, tools, broker, stopped, book, run_id, *, research_task=None):
        self.owner, self.tools, self.broker = owner, tools, broker
        self.stopped, self.book, self.run_id = stopped, book, run_id
        self.active = set()
        self.lock = Lock()
        self.used = False
        self.research_task = research_task
        self.worker = self.pending = None

    def prepare(self):
        if self.stopped() or self.worker:
            return
        identity = uuid4()
        self.active.add(identity)
        self.worker = ThreadPoolExecutor(max_workers=1)
        def reserve():
            start = monotonic()
            try:
                response = self.broker.request('POST', f'executions/{identity}/prepare')
            except DomainError as exc:
                self.book.event(self.run_id, {'type': 'sandbox.prepare_failed', 'sandbox_id': str(identity),
                                             'code': exc.code})
                self._cleanup(identity)
                return None
            self.book.event(self.run_id, {'type': 'sandbox.prepared', 'sandbox_id': str(identity),
                                         'elapsed_ms': round((monotonic()-start)*1000)})
            return identity, response
        self.pending = self.worker.submit(reserve)

    def execute(self, request, context):
        available = {spec.name: spec for spec in self.tools.specs()
                     if spec.name in context.run.allowed_tools and spec.name not in context.run.denied_tools}
        declared = request.tools or list(available)
        if request.input_refs or request.required_outputs or not set(declared) <= available.keys():
            raise DomainError('invalid_argument', 'Declare only snapshot_read/calculate; file access is not part of this experiment')
        selected = {name: available[name] for name in declared}
        contracts = {name: spec.fingerprint for name, spec in selected.items()}
        prepared = self.pending.result() if self.pending else None
        self.pending = None
        if prepared and time() >= prepared[1]['deadline'] - 1:
            self._cleanup(prepared[0])
            prepared = None
        image = prepared[1]['image'] if prepared else self.broker.images().get('javascript')
        if not image:
            raise DomainError('sandbox_unavailable', 'isolated JavaScript image is unavailable')
        identity = prepared[0] if prepared else uuid4()
        deadline = time() + 120
        code = request.code
        if not re.search(r'\bexport\s+default\b', code):
            code = 'export default async function({tools,input,materials,output,research}) {\n' + code + '\n}'
        inputs = dict(request.parameters)
        references = {}
        if self.research_task:
            inputs.update(symbols=self.research_task['symbols'], period=self.research_task['period'],
                          task_id=self.research_task['id'])
        payload = {'language': 'javascript', 'image': image, 'fingerprint': 'sha256:' + digest({**request.model_dump(), 'parameters': inputs}),
                   'deadline': deadline, 'code': code, 'inputs': inputs, 'materials': {},
                   'files': {}, 'outputs': [], 'contracts': contracts, 'in_flight': MAX_INFLIGHT}
        row = ProgramSnapshot(identity, 'javascript', datetime.fromtimestamp(deadline, timezone.utc), 'running', None)
        start = monotonic()
        business_timings = []
        submitted = None
        self.used = True
        with self.lock:
            self.active.add(identity)
        self.book.event(self.run_id, {'type': 'sandbox.started', 'sandbox_id': str(identity), 'code': code,
                                     'contracts': contracts, 'image': image})

        def authorize(_):
            if self.stopped():
                raise DomainError('cancelled', 'benchmark run stopped')

        def answer(frame):
            call_started = monotonic()
            status = 'interrupted'
            if frame.stage_id != identity or frame.tool_ref not in selected or frame.schema_version != contracts[frame.tool_ref]:
                return {'status': 'error', 'error': 'permission_denied'}
            marker = ROOT_OWNER.set(self.owner)
            origin = call_origin.set('ptc')
            try:
                inner = replace(context, run=replace(context.run, caller_mode='ptc'))
                spec = selected[frame.tool_ref]
                call = ToolCall(id=frame.request_id, logical_id=f'{identity}:{frame.request_id}',
                                name=frame.tool_ref, arguments=frame.arguments)
                result = asyncio.run(context.services.tools.invoke(spec, call, inner))
                if result.status != 'ok':
                    status = result.error or 'tool_failed'
                    return {'status': 'error', 'error': result.error or 'tool_failed'}
                value = json.loads(result.content) if isinstance(result.content, str) else result.content
                if self.research_task and frame.tool_ref == 'snapshot_read':
                    with self.lock:
                        references.setdefault(frame.arguments['symbol'], set()).update(value['source_refs'])
                status = 'ok'
                return {'status': 'ok', 'result': value}
            finally:
                call_origin.reset(origin)
                ROOT_OWNER.reset(marker)
                with self.lock:
                    business_timings.append({'tool': frame.tool_ref, 'request_id': frame.request_id,
                        'status': status,
                        'start_ms': round((call_started - start) * 1000),
                        'elapsed_ms': round((monotonic() - call_started) * 1000)})
        exited = False
        try:
            authorize(row)
            self.broker.request('POST', f'executions/{identity}', payload=payload)
            submitted = monotonic()
            result = drive(row, broker=self.broker, authorize=authorize, answer=answer)
            exited = True
            captured = result.get('result') or {}
            self.book.event(self.run_id, {'type': 'sandbox.finished', 'sandbox_id': str(identity),
                                         'envelope_recovery': result.get('envelope_recovery'),
                                         'elapsed_ms': round((monotonic() - start) * 1000), 'result': captured,
                                         'submit_ms': round((submitted - start) * 1000),
                                         'wait_ms': round((monotonic() - submitted) * 1000),
                                         'business_timings': list(business_timings)})
            envelope = captured.get('result', captured)
            return ResearchCapture(envelope, references, contracts) if self.research_task else envelope
        except BaseException as exc:
            self.book.event(self.run_id, {'type': 'sandbox.failed', 'sandbox_id': str(identity),
                                         'code': getattr(exc, 'code', type(exc).__name__),
                                         'elapsed_ms': round((monotonic() - start) * 1000),
                                         'diagnostic': getattr(exc, 'details', None),
                                         'submit_ms': round(((submitted or monotonic()) - start) * 1000),
                                         'wait_ms': round((monotonic() - submitted) * 1000) if submitted else 0,
                                         'business_timings': list(business_timings)})
            raise
        finally:
            if exited and self.worker:
                self.worker.submit(self._cleanup, identity)
            else:
                self._cleanup(identity)

    def _cleanup(self, identity):
        cleanup_started = monotonic()
        try:
            self.broker.cleanup(identity)
        except Exception:
            self.book.event(self.run_id, {'type': 'sandbox.cleanup_failed', 'sandbox_id': str(identity)})
            raise
        else:
            self.book.event(self.run_id, {'type': 'sandbox.cleaned', 'sandbox_id': str(identity),
                                         'elapsed_ms': round((monotonic() - cleanup_started) * 1000)})
            with self.lock:
                self.active.discard(identity)

    def cleanup(self):
        if self.worker:
            self.worker.shutdown(wait=True)
        with self.lock:
            ids = list(self.active)
        for identity in ids:
            try:
                self._cleanup(identity)
            except Exception:
                self._cleanup(identity)
