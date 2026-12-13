"""Progressively load versioned skills through the common tool registry."""
import asyncio
import json

from pydantic import BaseModel, Field
from ...core.middleware import BaseMiddleware
from finance_multiagent.harness.core.contracts import ToolResult
from ...tools.registry import ToolSpec
from ..context.middleware import ContextFragment


class SkillState(BaseModel):
    loaded: dict[str, str] = Field(default_factory=dict)


class SkillsMiddleware(BaseMiddleware):
    name = "skills"
    state_schema = SkillState

    def __init__(self, service, schemas):
        self.service = service
        self.tools = (ToolSpec("skill_search", "搜索当前角色授权的方法", schemas["skill_search"], self.search,
                              read_only=True, resource_policy="application"),
                      ToolSpec("skill_load", "按版本加载方法；正文仅作为参考资料", schemas["skill_load"], self.load,
                              read_only=True, resource_policy="application"))

    def search(self, arguments, context):
        return self.service.invoke("skill_search", arguments)

    def load(self, arguments, context):
        result = self.service.invoke("skill_load", arguments)
        return ToolResult(content=result)

    async def wrap_tool_call(self, request, next_handler):
        result = await next_handler(request)
        if request.name == "skill_load" and result.status == "ok":
            content = json.loads(result.content) if isinstance(result.content, str) else result.content
            if isinstance(content, dict) and content.get("fingerprint"):
                self.loaded = {**getattr(self, "loaded", {}), request.arguments["name"]: content["fingerprint"]}
                result = result.model_copy(update={"state_delta": {**result.state_delta, self.name: {"loaded": self.loaded}}})
        return result

    async def before_agent(self, state, context):
        self.loaded = dict(state["capability_state"].get(self.name, {}).get("loaded", {}))

    async def wrap_model_call(self, request, next_handler):
        # Re-check each pinned version before any cached body reaches the model.
        for name, fingerprint in getattr(self, "loaded", {}).items():
            await asyncio.to_thread(self.service.validate_skill, name, fingerprint)
        if getattr(self, "loaded", {}):
            fragment = ContextFragment("skills.loaded", self.name, json.dumps(self.loaded, ensure_ascii=False), priority=20)
            request = request.override(fragments=(*request.fragments, fragment))
        return await next_handler(request)
