"""Optional hooks are no-ops; mandatory governance is validated at assembly."""


class BaseMiddleware:
    name: str
    tools: tuple = ()
    state_schema = None

    async def before_agent(self, state, context):
        return None

    async def before_model(self, state, context):
        return None

    async def after_model(self, state, context):
        return None

    async def after_agent(self, state, context):
        return None

    async def wrap_model_call(self, request, next_handler):
        return await next_handler(request)

    async def wrap_tool_call(self, request, next_handler):
        return await next_handler(request)


def compose(middleware, method, terminal):
    handler = terminal
    for item in reversed(middleware):
        hook, downstream = getattr(item, method), handler

        async def wrapped(request, hook=hook, downstream=downstream):
            return await hook(request, downstream)

        handler = wrapped
    return handler
