"""A small model/action/observation loop with explicit durable boundaries."""
from copy import deepcopy
import inspect
import json
from time import time
from uuid import uuid4

from finance_multiagent.harness.core.contracts import ModelRequest
from finance_multiagent.harness.core.contracts import RunOutcome
from finance_multiagent.harness.core.contracts import ToolCall
from finance_multiagent.harness.core.contracts import ToolResult
from .middleware import compose
from .completion import validate_result


class AgentEngine:
    def __init__(self, *, model, dispatcher, checkpoints, middleware=(), system_prompt="",
                 response_schema=None, max_model_calls=40, max_tool_calls=60, completion_checks=(), input_source=None,
                 completion_tools=frozenset()):
        self.model, self.dispatcher, self.checkpoints = model, dispatcher, checkpoints
        self.middleware = tuple(middleware)
        names = [item.name for item in self.middleware]
        if len(names) != len(set(names)) or any(not name for name in names):
            raise ValueError("duplicate or empty middleware name")
        self.state_schemas = {item.name: item.state_schema for item in self.middleware}
        self.system_prompt, self.response_schema = system_prompt, response_schema
        self.max_model_calls, self.max_tool_calls = max_model_calls, max_tool_calls
        self.completion_checks = tuple(completion_checks)
        self.input_source = input_source
        self.completion_tools = frozenset(completion_tools)

    def _delta(self, state, namespace, delta):
        if delta is None:
            return
        if namespace not in self.state_schemas or not isinstance(delta, dict):
            raise ValueError("unregistered capability state update")
        current = {**state["capability_state"].get(namespace, {}), **delta}
        schema = self.state_schemas[namespace]
        if schema is not None:
            current = schema.model_validate(current).model_dump(mode="json")
        json.dumps(current, allow_nan=False)
        state["capability_state"][namespace] = deepcopy(current)

    async def _hooks(self, name, state, context, *, reverse=False):
        sequence = reversed(self.middleware) if reverse else self.middleware
        for middleware in sequence:
            delta = await getattr(middleware, name)(deepcopy(state), context)
            self._delta(state, middleware.name, delta)

    async def _commit(self, context, state):
        json.dumps(state, allow_nan=False)  # Reject clients, sessions and non-finite numbers.
        revision = await self.checkpoints.commit(context.run.namespace, state, state["revision"])
        state["revision"] = revision

    @staticmethod
    def _outcome(context, state):
        return RunOutcome(status=state["status"], answer=state.get("answer", ""),
                          usage=deepcopy(state["usage"]), reason=state.get("reason"),
                          wait_ref=state.get("wait_ref"), structured=state.get("structured"),
                          checkpoint_ref=f"{context.run.namespace}:{state['revision']}")

    async def _finish(self, context, state, status, reason=None):
        state.update(status=status, phase="terminal", reason=reason, wait_ref=None)
        await self._hooks("after_agent", state, context, reverse=True)
        await self._commit(context, state)
        return self._outcome(context, state)

    @staticmethod
    def _append_inputs(state, messages):
        seen = {m.get("id") for m in state["messages"] if m.get("id")}
        for message in messages:
            if message.get("role") != "user":
                raise ValueError("live input must be a user message")
            if message.get("id") and message["id"] in seen:
                continue
            state["messages"].append(deepcopy(message))
            if message.get("id"):
                seen.add(message["id"])

    async def run(self, context, *, messages=(), resume=False, continue_run=False):
        stored = await self.checkpoints.load(context.run.namespace)
        if stored is not None:
            expected = {"workspace_id": context.run.workspace_id, "user_id": context.run.user_id,
                        "namespace": context.run.namespace}
            if stored["identity"] != expected:
                raise PermissionError("checkpoint identity mismatch")
            if not resume:
                raise ValueError("existing invocation requires explicit resume")
            if messages and not continue_run:
                raise ValueError("resume cannot silently replace input")
            state = deepcopy(stored)
            if continue_run:
                if state["phase"] != "terminal" or state["status"] != "completed" or not messages:
                    raise ValueError("continuation requires completed invocation and new input")
                self._append_inputs(state, messages)
                state.update(phase="model", answer="", structured=None, reason=None, completion_source=None)
            if state["phase"] == "terminal":
                return self._outcome(context, state)
            state.update(status="running", wait_ref=None)
            if state["phase"] == "waiting":
                state["phase"] = "tools"
        else:
            if resume:
                raise ValueError("checkpoint not found")
            state = {"revision": 0, "engine_version": "loop.v1", "phase": "model", "status": "running",
                     "identity": {"workspace_id": context.run.workspace_id, "user_id": context.run.user_id,
                                  "namespace": context.run.namespace},
                     "messages": deepcopy(list(messages)), "capability_state": {}, "pending": [],
                     "model_calls": 0, "tool_calls": 0, "usage": {"input_tokens": 0, "output_tokens": 0}}
            await self._commit(context, state)
        await self._hooks("before_agent", state, context)
        while True:
            if context.cancelled():
                return await self._finish(context, state, "cancelled", "cancelled")
            if state["phase"] == "finishing":
                source = state.get('completion_source')
                if source:
                    try:
                        if source['tool'] not in self.completion_tools:
                            raise ValueError('completion tool no longer authorized')
                        validate_result(state.get('structured'), self.response_schema)
                    except (ValueError, TypeError):
                        return await self._finish(context, state, 'partial', 'program_result_invalid')
                    if context.run.deadline is not None and time() >= context.run.deadline:
                        return await self._finish(context, state, 'partial', 'deadline_exceeded')
                    if self.input_source:
                        incoming = self.input_source()
                        if inspect.isawaitable(incoming):
                            incoming = await incoming
                        if incoming:
                            self._append_inputs(state, incoming)
                            state.update(phase='model', answer='', structured=None, completion_source=None)
                            await self._commit(context, state)
                            continue
                for check in self.completion_checks:
                    decision = await check(deepcopy(state), context)
                    if decision is not None:
                        status, reason = decision
                        return await self._finish(context, state, status, reason)
                return await self._finish(context, state, "completed")
            if context.cancelled():
                return await self._finish(context, state, "cancelled", "cancelled")
            if context.run.deadline is not None and time() >= context.run.deadline:
                return await self._finish(context, state, "partial", "deadline_exceeded")
            if state["phase"] == "tools":
                while state["pending"]:
                    if context.cancelled():
                        return await self._finish(context, state, "cancelled", "cancelled")
                    if state["tool_calls"] >= self.max_tool_calls:
                        return await self._finish(context, state, "partial", "tool_call_limit")
                    call = ToolCall.model_validate(state["pending"][0])

                    async def execute(request):
                        return await self.dispatcher.execute(request, context)

                    result = await compose(self.middleware, "wrap_tool_call", execute)(call)
                    if not isinstance(result, ToolResult):
                        raise TypeError("dispatcher must return ToolResult")
                    completion = None
                    if result.completion is not None and result.status == 'ok':
                        batch = next((m.get('tool_calls', []) for m in reversed(state['messages'])
                                      if m.get('role') == 'assistant'), [])
                        try:
                            if call.name not in self.completion_tools or len(batch) != 1:
                                raise ValueError('completion requires an authorized tool and a single-call batch')
                            completion = validate_result(result.completion, self.response_schema)
                        except (ValueError, TypeError) as error:
                            result = result.model_copy(update={'status': 'error', 'error': 'program_result_invalid',
                                'content': {'message': str(error)}, 'completion': None})
                    for owner, delta in result.state_delta.items():
                        self._delta(state, owner, delta)
                    if result.status == "waiting":
                        if not result.wait_ref:
                            raise ValueError("waiting requires a durable reference")
                        state.update(phase="waiting", status="waiting", wait_ref=result.wait_ref)
                        await self._commit(context, state)
                        return self._outcome(context, state)
                    content = result.content
                    if result.status in {"error", "unknown_outcome"}:
                        content = {"status": result.status, "error": result.error, "data": content}
                    state["messages"].append({"role": "tool", "tool_call_id": call.id,
                                              "content": content if isinstance(content, str) else
                                              json.dumps(content, ensure_ascii=False, allow_nan=False)})
                    state["pending"].pop(0)
                    state["tool_calls"] += 1
                    if completion is not None:
                        state.update(phase='finishing', structured=deepcopy(completion),
                                     answer=json.dumps(completion, ensure_ascii=False, allow_nan=False),
                                     completion_source={'tool': call.name, 'call_id': call.id})
                    await self._commit(context, state)
                    if state['phase'] == 'finishing':
                        break
                    if result.status == "unknown_outcome":
                        return await self._finish(context, state, "partial", "unknown_tool_outcome")
                if state['phase'] == 'finishing':
                    continue
                state["phase"] = "model"
            if state["model_calls"] >= self.max_model_calls:
                return await self._finish(context, state, "partial", "model_call_limit")
            if self.input_source:
                incoming = self.input_source()
                if inspect.isawaitable(incoming):
                    incoming = await incoming
                self._append_inputs(state, incoming or ())
            await self._hooks("before_model", state, context)
            request = ModelRequest(messages=deepcopy(state["messages"]),
                                   tools=await self.dispatcher.describe(deepcopy(state), context),
                                   system_prompt=self.system_prompt, response_schema=self.response_schema,
                                   attempt_id=str(uuid4()), capability_state=deepcopy(state["capability_state"]))
            state.update(phase="model_inflight", model_calls=state["model_calls"] + 1,
                         model_attempt_id=request.attempt_id)
            await self._commit(context, state)

            async def complete(value):
                return await self.model.complete(value, context)

            response = await compose(self.middleware, "wrap_model_call", complete)(request)
            if response.usage:
                for key in state["usage"]:
                    state["usage"][key] += response.usage.get(key, 0)
            if response.finish_reason not in {"stop", "tool_calls"}:
                state["answer"] = response.content
                return await self._finish(context, state, "partial", response.finish_reason)
            ids = [call.id for call in response.tool_calls]
            if len(ids) != len(set(ids)):
                raise ValueError("duplicate tool call id")
            message = {"role": "assistant", "content": response.content}
            if response.tool_calls:
                message["tool_calls"] = [call.model_dump(exclude={"logical_id"}) for call in response.tool_calls]
            state["messages"].append(message)
            state["pending"] = [call.model_copy(update={
                "logical_id": f"{context.run.namespace}:{state['model_calls']}:{call.id}"
            }).model_dump() for call in response.tool_calls]
            state["phase"] = "tools" if state["pending"] else "finishing"
            if not state["pending"]:
                state.update(answer=response.content, structured=response.structured, completion_source=None)
            await self._hooks("after_model", state, context, reverse=True)
            await self._commit(context, state)
