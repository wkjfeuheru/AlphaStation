"""Synchronous worker bridge to the one AgentEngine; no provider construction."""
import asyncio
from ..core.messages import to_wire
from ...shared.errors import DomainError


class TurnCancelled(Exception):
    pass


def launch(*, engine, store, context, checkpoint_thread, history, user_text,
           resume_checkpoint, inputs, check_restored):
    async def execute():
        stored = await store.load(checkpoint_thread)
        messages = [to_wire(m) for m in history]
        if user_text is not None:
            messages.append({"role": "user", "content": user_text})
        continuation = False
        before_usage = {"input_tokens": 0, "output_tokens": 0}
        if stored:
            check_restored(stored)
            before_usage = stored["usage"] if not resume_checkpoint else before_usage
            if stored["phase"] == "terminal" and not resume_checkpoint:
                messages = inputs()
                continuation = bool(messages)
            else:
                messages = []
        result = await engine.run(context, messages=messages if not stored or continuation else (),
                                  resume=stored is not None, continue_run=continuation)
        if result.status == "cancelled":
            raise TurnCancelled()
        if result.status != "completed":
            raise DomainError("agent_" + result.status, result.reason or result.status,
                              {"checkpoint": result.checkpoint_ref, "wait_ref": result.wait_ref})
        usage = {"prompt_tokens": result.usage["input_tokens"] - before_usage["input_tokens"],
                 "completion_tokens": result.usage["output_tokens"] - before_usage["output_tokens"]}
        return result.answer, usage, result.checkpoint_ref

    try:
        return asyncio.run(execute())
    except (DomainError, TurnCancelled):
        raise
    except asyncio.CancelledError as exc:
        raise TurnCancelled() from exc
    except Exception as exc:
        if getattr(exc, "status_code", None) in {401, 403}:
            raise DomainError("model_authentication_failed", "模型凭证无效或访问未获授权") from exc
        raise DomainError("upstream_unavailable", "Agent 执行失败", retryable=True) from exc

