"""Only visible model responses are archived; reasoning is never requested or saved."""
import inspect
from ...core.middleware import BaseMiddleware


class TranscriptMiddleware(BaseMiddleware):
    name = 'transcript'

    def __init__(self, emit, *, run=None):
        self.emit = emit
        self.run = run

    async def wrap_model_call(self, request, next_handler):
        response = await next_handler(request)
        identity = ({'run_id':self.run.run_id,'role':self.run.role,'namespace':self.run.namespace,
                     'parent_run_id':self.run.parent_run_id} if self.run is not None else {})
        value = self.emit({'type':'transcript.agent_result', **identity, '_log':{
            'content':response.content, 'tool_calls':[c.model_dump(mode='json') for c in response.tool_calls],
            'structured':response.structured, 'finish_reason':response.finish_reason}})
        if inspect.isawaitable(value):
            await value
        return response

    async def wrap_tool_call(self, request, next_handler):
        # The gateway records raw execution; this records the observation returned to the Agent,
        # including dispatcher misses and middleware refusals before reaching that gateway.
        result = None
        try:
            result = await next_handler(request)
            return result
        finally:
            import sys
            error = sys.exception()
            outcome = (result.model_dump(mode='json') if result is not None else
                       {'status':'error','error':getattr(error,'code',type(error).__name__)})
            value = self.emit({'type':'transcript.tool_message',
                'run_id':self.run.run_id if self.run is not None else None,
                'call_id':request.logical_id,'tool':request.name,
                '_log':{'arguments':request.arguments,'result':outcome}})
            if inspect.isawaitable(value):
                await value
