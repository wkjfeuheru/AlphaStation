"""Shared isolated engine bridge. Caller supplies the model and private workspace."""

import json
import os
from copy import deepcopy
from dataclasses import replace
from threading import Event, Lock, Thread
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

from benchmarks.harness.tools import call_origin

from finance_multiagent.harness.runtime.invocations import tool_call_id
from finance_multiagent.harness.tools.adapter import CallableTool
from finance_multiagent.harness.tools.registry import ToolSpec
from finance_multiagent.shared.errors import DomainError

from .budget import estimate_input, estimator_for, summarize
from .delivery import VERSION as DELIVERY_VERSION, schema_for, unpack
from .faults import Controller
from .sources import TOOLS, CoverageGap, FrozenClient, complete_receipt
from .timing import TaskTiming, timed_services


class ProbeModel:
    """Guard task limits and retain provider decisions even when validation rejects a call."""

    def __init__(self, model, limits, case_id=None, *, timing=None):
        self.timing = timing or TaskTiming()
        self.case_id = case_id
        self.estimator = estimator_for(model)
        self.reservations = {}
        self.budget_events = []
        self.model = model
        self.request_limit, _, self.token_limit, _ = limits
        self.decisions = []
        self.tokens = 0
        self.requests = 0
        self.user_turn = 1
        self.usage = []
        self.feedback = []
        self.observed = False

    def request_size(self, request):
        return self.model.request_size(request)

    def reject(self, quote, dimension, source, **fields):
        self.budget_events.append(
            dict(
                quote,
                event="budget.reservation_rejected",
                case_id=self.case_id,
                dimension=dimension,
                source=source,
                model_requests=self.requests,
                model_request_limit=self.request_limit,
                **fields,
            )
        )

    def quote(self, attempt, bound, output):
        estimate = estimate_input(bound, self.estimator)
        quote = dict(
            attempt_id=attempt,
            estimator=self.estimator,
            window_input_bound=bound,
            estimated_input_tokens=estimate,
            reserved_output_tokens=output,
            required_tokens=estimate + output,
        )
        if self.requests >= self.request_limit:
            self.reject(quote, "model_calls", "probe")
            raise DomainError("budget_exceeded", "MODEL_CALL_LIMIT")
        deficit = self.tokens + quote["required_tokens"] - self.token_limit
        if deficit > 0:
            self.reject(
                quote,
                "tokens",
                "probe",
                budget_limit=self.token_limit,
                spent_tokens=self.tokens,
                remaining_tokens=self.token_limit - self.tokens,
                shortfall=deficit,
            )
            raise DomainError("budget_exceeded", "TOKEN_LIMIT")
        return quote

    def _record_usage(self, quote, usage, start):
        self.tokens += usage["input_tokens"] + usage["output_tokens"]
        self.usage.append(
            dict(
                **quote,
                input_error=quote["estimated_input_tokens"] - usage["input_tokens"],
                input_tokens=usage["input_tokens"],
                output_tokens=usage["output_tokens"],
                elapsed_ms=round((monotonic() - start) * 1000),
                user_turn=self.user_turn,
            )
        )

    async def complete(self, request, context):
        if request.max_output_tokens > 4096:
            request = request.override(max_output_tokens=4096)
        attempt = getattr(request, "attempt_id", "")
        quote = self.reservations.pop(attempt, None)
        if quote is None:
            # Standalone offline probes have no gateway or SQL reservation.
            quote = self.quote(
                attempt, self.request_size(request), request.max_output_tokens
            )
        self.requests += 1
        for message in getattr(request, "messages", []):
            if message.get("role") == "tool":
                item = dict(
                    id=message.get("tool_call_id"), content=message.get("content")
                )
                if item not in self.feedback:
                    self.feedback.append(item)
                if any(
                    word in str(item)
                    for word in (
                        "upstream_timeout",
                        "请求超时",
                        "本次程序在数据请求成功后交付失败",
                    )
                ):
                    self.observed = True
        start = monotonic()
        try:
            with self.timing.measure("model"):
                response = await self.model.complete(request, context)
        except BaseException as exc:
            # Match ModelGateway's treatment of failed attempts with known usage.
            usage = getattr(exc, "usage", None)
            if usage and all(
                usage.get(k) is not None for k in ("input_tokens", "output_tokens")
            ):
                self._record_usage(quote, usage, start)
            raise
        usage = response.usage
        if not usage or any(
            usage.get(k) is None for k in ("input_tokens", "output_tokens")
        ):
            raise DomainError("contract_violation", "missing usage")
        self._record_usage(quote, usage, start)
        for call in response.tool_calls or ():
            self.decisions.append(
                dict(
                    turn=self.requests,
                    user_turn=self.user_turn,
                    id=call.id,
                    name=call.name,
                    args=deepcopy(call.arguments),
                )
            )
        if self.tokens > self.token_limit:
            # The gateway must settle known usage even when an estimate was low.
            error = DomainError("budget_exceeded", "TOKEN_LIMIT")
            error.usage = usage
            raise error
        return response


class Tools:
    """A single task's fixture client, receipt scope and attempt log."""

    def __init__(self, limit, controller=None):
        from finance_multiagent.application.sources.service import SourceService

        self.client = FrozenClient(controller)
        self.source = SourceService(client_factory=lambda _: self.client)
        self.connector = SimpleNamespace(
            name="iwencai",
            discovered_tools=[
                dict(name=d["name"], input_schema=d["inputSchema"])
                for d in self.client.list_tools()
            ],
        )
        self.business = []
        self.lock = Lock()
        self.limit = limit
        self.receipts = {}
        self.sandbox = []
        self.program_id = None

    def event(self, run_id, event):
        self.sandbox.append(event)
        if event["type"] == "sandbox.started":
            self.program_id = event["sandbox_id"]

    def invoke(self, name, args):
        logical = tool_call_id.get() or uuid4().hex
        ptc = call_origin.get() == "ptc"
        key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        with self.lock:
            prior = self.receipts.get(key) if ptc and self.program_id else None
            hit = bool(prior and prior[0] != self.program_id)
            call = dict(
                id=logical,
                tool=name,
                args=deepcopy(args),
                status="error",
                attempts=0,
                reused=hit,
                origin="ptc" if ptc else "direct",
            )
            self.business.append(call)
            if hit:
                result = deepcopy(prior[1])
                call.update(
                    status="success",
                    rows=result.get("datas", result.get("data")),
                    receipt=prior[2],
                    units=deepcopy(result.get("units", {})),
                )
                return result
            if sum(c["attempts"] for c in self.business) >= self.limit:
                raise DomainError("budget_exceeded", "tool limit")
            call["attempts"] = 1
        try:
            result = self.source._upstream(self.connector, name, args)
        except CoverageGap as exc:
            call["error"] = "snapshot_gap"
            raise DomainError(
                "invalid_argument", "快照未覆盖本次查询，请检查标的、年度和指标。"
            ) from exc
        except DomainError as exc:
            call["error"] = exc.code
            raise
        rows = result.get("datas", result.get("data"))
        with self.lock:
            call.update(
                status="success", rows=rows, units=deepcopy(result.get("units", {}))
            )
            if ptc and self.program_id and complete_receipt(name, args, rows):
                self.receipts[key] = (self.program_id, deepcopy(result), logical)
        return result

    def specs(self):
        return [
            ToolSpec(
                d["name"],
                d["description"],
                d["inputSchema"],
                lambda args, ctx, n=d["name"]: self.invoke(n, args),
                read_only=True,
                caller_modes=frozenset(TOOLS[d["name"]]["caller_modes"]),
                resource_policy="application",
            )
            for d in self.client.list_tools()
        ]

    def adapters(self):
        return [
            CallableTool(
                s.name,
                s.description,
                s.schema,
                lambda args, t=s: t.handler(args, None),
                trusted_spec=s,
            )
            for s in self.specs()
        ]


def run_isolated(factory, task, model, *, files=None, record=None):
    if (
        model is None
        or os.getenv("FMA_BENCH_INTEGRATION") != "1"
        or not os.getenv("POSTGRES_DB", "").endswith("_s1_test")
    ):
        raise ValueError(
            "dedicated isolated benchmark stack and explicit model required"
        )
    from benchmarks.harness.runtime import create_owner
    from benchmarks.harness.sandbox import FrozenProgramRuntime

    timing = TaskTiming()
    state = {} if record is None else record
    state["timing"] = timing.data
    Checkpoints, Budget = timed_services(timing)
    from finance_multiagent.agents.profiles import main_profile
    from finance_multiagent.application import runtime as app
    from finance_multiagent.application.research import root_state
    from finance_multiagent.application.research.root_worker import _heartbeat
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.harness.tools.adapter import adapt_workspace

    from .pilot import after_program, pilot_instructions

    class IsolatedProgram(FrozenProgramRuntime):
        def execute(self, request, context):
            result = super().execute(request, context)
            after_program(self.tools)
            return result

    profile = main_profile().model_copy(
        update=dict(
            planning="off",
            delegate=False,
            ptc=True,
            child_ptc=False,
            skills=False,
            memory="off",
        )
    )
    prompt = task["turns"][0]
    with timing.measure("create_owner"):
        owner, workspace, plan_id = create_owner(
            factory, {"instruction": prompt}, profile
        )
    controller = Controller(task["id"] if task["base"] else None)
    tools = Tools(task["limits"][1], controller)
    model = ProbeModel(model, task["limits"], task["id"], timing=timing)
    done, stopped = Event(), Event()
    start = monotonic()

    def stop():
        return stopped.is_set() or monotonic() - start >= task["limits"][3]

    program = IsolatedProgram(owner, tools, app.sandbox(), stop, tools, task["id"])
    adapters = tools.adapters()
    if files is not None:
        adapters.extend(
            t for t in adapt_workspace(files) if t.name in ("read", "write")
        )
    state.update(
        decisions=model.decisions,
        business=tools.business,
        sandbox=tools.sandbox,
        usage=model.usage,
        budget_events=model.budget_events,
        feedback=model.feedback,
        faults=controller.events,
        answers=[],
        files={},
        file_events=files.events if files is not None else [],
    )
    if files is not None:
        state["delivery_version"] = DELIVERY_VERSION
    previous = app.dependencies()
    marker = ROOT_OWNER.set(owner)
    heartbeat = Thread(target=_heartbeat, args=(owner, done, stopped), daemon=True)
    heartbeat.start()
    try:
        app.configure(replace(previous, program_runtime=lambda _: program))
        history = []
        timing.data["initialization_ms"] = timing.elapsed()
        for index, text in enumerate(task["turns"], 1):
            model.user_turn = index
            schema = schema_for(task, index) if files is not None else None
            answer, _, checkpoint = app.run_agent(
                mode="task",
                tools=adapters,
                checkpoint_thread=f"execution:{plan_id}:{index}",
                user_text=text,
                output_schema=schema,
                history=history,
                preload_tools=None if files is not None else (),
                on_token=lambda *_: None,
                should_stop=stop,
                model=model,
                saver=Checkpoints(factory.kw["bind"]),
                budget=Budget(workspace, "leader", plan_id=plan_id, probe=model),
                prompt=pilot_instructions(task)
                if files is not None
                else "Use authorized tools to complete the request.",
                profile=profile,
            )
            if schema is not None:
                try:
                    answer, notes = unpack(answer, schema)
                except (TypeError, ValueError) as exc:
                    raise DomainError("invalid_delivery", "结果不符合交付契约") from exc
                if notes:
                    state["delivery_notes"] = notes
            history.extend(
                [
                    dict(role="user", content=text),
                    dict(role="assistant", content=answer),
                ]
            )
            state["answers"].append(answer)
            state["answer"] = answer
        with timing.measure("finalize"), factory() as session:
            root_state.finish(
                session,
                owner,
                {"summary": "offline execution probe"},
                checkpoint=checkpoint,
            )
            session.commit()
        return state
    except BaseException:
        with timing.measure("finalize"), factory() as session:
            root_state.fail(session, owner, "offline_probe_failed")
            session.commit()
        raise
    finally:
        try:
            state.update(
                requests=model.requests,
                budget_summary=summarize(model.usage),
                tokens=model.tokens if model.requests == len(model.usage) else None,
                observed_fault=model.observed,
                elapsed_ms=round((monotonic() - start) * 1000),
            )
            with timing.measure("program_cleanup"):
                program.cleanup()
            if files is not None and (files.root / "report.csv").is_file():
                state["files"]["report.csv"] = (files.root / "report.csv").read_text(
                    "utf8"
                )
        finally:
            with timing.measure("shutdown"):
                done.set()
                stopped.set()
                heartbeat.join(timeout=10)
                ROOT_OWNER.reset(marker)
                app.configure(previous)
            timing.finish(tools.sandbox)
