"""Recall contributes context; storage and permission checks belong to its service."""

import asyncio
from .prompts import render

from ...core.middleware import BaseMiddleware
from ..context.middleware import ContextFragment


class MemoryMiddleware(BaseMiddleware):
    name = "memory"

    def __init__(self, service):
        self.service = service

    async def before_agent(self, state, context):
        self.context = context

    async def wrap_model_call(self, request, next_handler):
        recalled = await asyncio.to_thread(self.service.recall, self.context)
        if recalled:
            fragments = tuple(
                ContextFragment(
                    "memory.recalled:" + item["id"],
                    self.name,
                    render(item),
                    priority=(1000 if item["kind"] == "preference" else 10) - rank,
                    references=(item["id"],),
                    required=False,
                )
                for rank, item in enumerate(recalled)
            )
            request = request.override(fragments=(*request.fragments, *fragments))
        return await next_handler(request)
