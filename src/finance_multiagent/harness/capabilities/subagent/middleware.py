import hashlib
import json

from ...core.middleware import BaseMiddleware
from finance_multiagent.harness.core.contracts import ToolResult
from ...tools.registry import ToolSpec
from ..context.middleware import ContextFragment
from .results import check_size
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.harness.ports.models import StructuredOutputError


class SubagentMiddleware(BaseMiddleware):
    name = "subagent"

    def __init__(self, service, *, dispatch_schema, wait_schema):
        self.service = service
        self.tools = (
            ToolSpec("task", "委派已授权角色执行有界子任务；相同调用恢复时不会重复创建", dispatch_schema, self.dispatch,
                     resource_policy="application"),
            ToolSpec("task_wait", "等待既有子任务；没有独立工作时持久化等待并释放 worker", wait_schema, self.wait,
                     resource_policy="application"),
        )

    def dispatch(self, args, context):
        if context.run.depth != 0 or context.run.role != "main":
            return ToolResult(status="error", error="PERMISSION_DENIED")
        return ToolResult(content=self.service.dispatch(args, context))

    def wait(self, args, context):
        if context.run.depth != 0 or context.run.role != "main":
            return ToolResult(status="error", error="PERMISSION_DENIED")
        result = self.service.wait(args, context)
        if result.get("status") == "waiting":
            identity = json.dumps([context.run.namespace, args], sort_keys=True)
            return ToolResult(status="waiting", content=result,
                              wait_ref="tasks:" + hashlib.sha256(identity.encode()).hexdigest())
        return ToolResult(content=result)


class SubagentOutputMiddleware(BaseMiddleware):
    """Validate final responses only; program/tool requests retain their contracts."""
    name = "subagent_output"

    def __init__(self, limits):
        self.limits = limits

    async def before_agent(self, state, context):
        # A pre-upgrade finishing checkpoint already contains accepted inference.
        # Do not relabel it as having passed a policy that did not exist then.
        if state.get("phase") not in {"finishing", "terminal"}:
            return {"version": self.limits.version}

    async def wrap_model_call(self, request, next_handler):
        from jsonschema import Draft202012Validator
        fragment = ContextFragment("subagent.output", self.name,
            f"最终结果必须符合输出 Schema，UTF-8 JSON 不超过 {self.limits.model_bytes} 字节。"
            "summary 只写结论、口径和必要限制；missing 只写未解决缺口。"
            "不复述过程、工具原始数据或父任务要求；详细材料通过授权产物引用提供。", priority=90)
        try:
            response = await next_handler(request.override(fragments=(*request.fragments, fragment)))
        except StructuredOutputError as exc:
            raise DomainError("subagent_result_invalid", "子任务结果不符合结构化输出契约") from exc
        if response.tool_calls or response.finish_reason not in {"stop", "tool_calls"}:
            return response
        try:
            if len(response.content.encode("utf-8")) > self.limits.model_bytes:
                raise DomainError("subagent_result_limit", "子任务结果超过输出预算")
            value = json.loads(response.content)
            if request.response_schema is None or not isinstance(value, dict):
                raise ValueError("missing structured schema")
            if any(Draft202012Validator(request.response_schema).iter_errors(value)):
                raise ValueError("invalid structured result")
            if response.structured is not None and response.structured != value:
                raise ValueError("conflicting structured result")
            check_size(value, self.limits.model_bytes, stage="model")
        except (ValueError, TypeError) as exc:
            raise DomainError("subagent_result_invalid", "子任务结果不符合结构化输出契约") from exc
        return response
