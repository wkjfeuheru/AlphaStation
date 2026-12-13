"""Keep large tool payloads in authorized artifacts, outside model history."""
import asyncio
import json

from ...core.middleware import BaseMiddleware


class OutputMiddleware(BaseMiddleware):
    name = "context_outputs"

    def __init__(self, artifacts, limit=24000):
        self.artifacts, self.limit = artifacts, limit

    async def before_agent(self, state, context):
        self.context = context

    async def wrap_tool_call(self, request, next_handler):
        result = await next_handler(request)
        if result.status == "ok":
            raw = json.dumps(result.content, ensure_ascii=False, allow_nan=False).encode()
            if len(raw) > self.limit:
                reference = await asyncio.to_thread(self.artifacts.offload, self.context, request, result)
                result = result.model_copy(update={"content": {"artifact_ref": reference,
                    "bytes": len(raw), "summary": "工具结果已保存为产物，请按需分页读取。"}})
        return result
