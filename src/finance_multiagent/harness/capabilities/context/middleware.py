"""Combine immutable contributions and delegate window management to a service."""
import asyncio
from dataclasses import dataclass

from ...core.middleware import BaseMiddleware


@dataclass(frozen=True)
class ContextFragment:
    id: str
    capability: str
    content: str
    priority: int = 0
    references: tuple[str, ...] = ()
    required: bool = True


class ContextMiddleware(BaseMiddleware):
    name = "context"

    def __init__(self, service):
        self.service = service

    async def wrap_model_call(self, request, next_handler):
        unique = {}
        for fragment in request.fragments:
            if fragment.id in unique and unique[fragment.id] != fragment:
                raise ValueError("conflicting context fragment versions")
            unique[fragment.id] = fragment
        fragments = sorted(unique.values(), key=lambda value: (-value.priority, value.id))
        revised = await asyncio.to_thread(self.service.prepare, request.override(fragments=tuple(fragments)))
        if revised.fragments:
            raise ValueError("context service must allocate all fragments before model dispatch")
        return await next_handler(revised)
