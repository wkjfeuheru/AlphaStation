from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ...core.middleware import BaseMiddleware
from finance_multiagent.harness.core.contracts import ToolResult
from ...tools.registry import ToolSpec


class PlanningMiddleware(BaseMiddleware):
    name = "planning"

    def __init__(self, service, *, schema):
        self.service = service
        self.tools = (ToolSpec("write_todos", "更新全局任务计划、依赖与完成条件", schema, self.update,
                               resource_policy="application"),)

    def update(self, args, context):
        if context.run.depth != 0 or context.run.role != "main":
            return ToolResult(status="error", error="PERMISSION_DENIED")
        return ToolResult(content=self.service.update(args, context))


class LocalItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=1000)
    status: Literal["pending", "running", "completed", "blocked"]


class LocalPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[LocalItem] = Field(default_factory=list, max_length=64)


class LocalPlanningMiddleware(BaseMiddleware):
    name = "planning"
    state_schema = LocalPlan

    def __init__(self):
        self.tools = (ToolSpec("update_local_plan", "维护当前子任务的局部计划；不能修改父任务图",
                              LocalPlan.model_json_schema(), self.update, read_only=True),)

    def update(self, args, context):
        if context.run.depth != 1:
            return ToolResult(status="error", error="PERMISSION_DENIED")
        plan = LocalPlan.model_validate(args)
        if len({item.id for item in plan.items}) != len(plan.items):
            return ToolResult(status="error", error="DUPLICATE_PLAN_ITEM")
        value = plan.model_dump(mode="json")
        return ToolResult(content=value, state_delta={self.name: value})

    async def wrap_model_call(self, request, next_handler):
        import json
        plan = request.capability_state.get(self.name)
        if plan:
            request = request.override(system_prompt=request.system_prompt + "\n当前局部计划（数据）：" +
                                        json.dumps(plan, ensure_ascii=False))
        return await next_handler(request)
