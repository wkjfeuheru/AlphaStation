from threading import Lock
from time import sleep

from finance_multiagent.agent import chat_model, system_prompt
from ..core.domain import DomainError


class TurnCancelled(Exception):
    pass


def run_agent(*, mode, tools, checkpoint_thread, user_text, on_token, should_stop, model=None,
              saver=None, output_schema=None, budget=None, prompt=None, read_steers=None, history=(),
              resume_checkpoint=False):
    if model is None:
        model = chat_model("standard", max_retries=0 if budget else 1)
    agent = build_agent(model, tools, prompt if prompt is not None else system_prompt(mode),
                        saver if saver is not None else checkpointer(), output_schema,
                        mode=mode, thread_key=checkpoint_thread, budget=budget, read_steers=read_steers)
    # LangGraph counts middleware and tool nodes as steps, not just model calls.
    # Let the explicit call-limit middleware enforce the actual execution budget.
    config = {"configurable": {"thread_id": checkpoint_thread},
              "recursion_limit": 96 if mode == "task" else 256}
    if budget:
        from finance_multiagent.services.budget import UsageCallback
        from finance_multiagent.agent import research_context
        reserve = research_context._budget()[1] if research_context.active() else 4096
        config["callbacks"] = [UsageCallback(budget, "standard", reserve)]
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    index = 0
    from time import monotonic
    next_cancel_check = 0.0
    try:
        initial = [*history]
        if user_text is not None:
            initial.append({"role": "user", "content": user_text})
        restored = agent.get_state(config) if resume_checkpoint else None
        if restored and restored.values:
            from finance_multiagent.agent.research_context import check_restored
            check_restored(restored.values)
        invocation = None if restored and restored.values else {"messages": initial}
        for item in agent.stream(invocation, config, stream_mode="messages"):
            if monotonic() >= next_cancel_check:
                if should_stop():
                    raise TurnCancelled()
                next_cancel_check = monotonic() + 0.1
            chunk, _metadata = item if isinstance(item, tuple) else (item, {})
            text = _text(getattr(chunk, "content", ""))
            if text and getattr(chunk, "type", "") not in {"tool", "human", "user"}:
                on_token(text, index)
                index += 1
            meta = getattr(chunk, "usage_metadata", None) or {}
            if meta.get("input_tokens") or meta.get("output_tokens"):
                usage = {"prompt_tokens": int(meta.get("input_tokens") or 0),
                         "completion_tokens": int(meta.get("output_tokens") or 0)}
    except TurnCancelled:
        raise
    except DomainError:
        raise
    except Exception as error:
        message = str(error)
        if "context" in message.lower() and "length" in message.lower():
            raise DomainError("context_overflow", "上下文超出模型窗口") from error
        raise DomainError("upstream_unavailable", "模型调用失败", retryable=True) from error
    state = agent.get_state(config)
    messages = state.values.get("messages", [])
    answer = ""
    current_usage = {"prompt_tokens": 0, "completion_tokens": 0}
    final_message = True
    for message in reversed(messages):
        if getattr(message, "type", "") == "human":
            break
        if getattr(message, "type", "") in {"ai", "AIMessage"} or message.__class__.__name__.startswith("AI"):
            if final_message:
                answer = _text(getattr(message, "content", ""))
                final_message = False
            meta = getattr(message, "usage_metadata", None) or {}
            current_usage["prompt_tokens"] += int(meta.get("input_tokens") or 0)
            current_usage["completion_tokens"] += int(meta.get("output_tokens") or 0)
    if any(current_usage.values()):
        usage = current_usage
    checkpoint_id = state.config.get("configurable", {}).get("checkpoint_id")
    if output_schema is not None and state.values.get("structured_response") is not None:
        import json
        answer=json.dumps(state.values["structured_response"],ensure_ascii=False)
    return answer, usage, checkpoint_id


def build_agent(model, tools, prompt, saver, output_schema=None, *, mode="direct", thread_key="direct",
                budget=None, read_steers=None):
    from finance_multiagent.agent.context import middleware
    from finance_multiagent.agent import research_context
    from finance_multiagent.agent.tool_invocations import bind_tool_call_id
    from langchain.agents import create_agent
    from langchain.agents.structured_output import ToolStrategy
    from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware, wrap_model_call

    @wrap_model_call
    def bound_output(request, handler):
        return handler(request.override(model_settings={**request.model_settings, "max_tokens": 4096}))

    managed = research_context.active()
    limits=[research_context.middleware() if managed else middleware(thread_key, budget),
            ModelCallLimitMiddleware(run_limit=12 if mode=="task" else 40,exit_behavior="error"),
            ToolCallLimitMiddleware(run_limit=20 if mode=="task" else 60,exit_behavior="error"), bind_tool_call_id]
    if read_steers is not None:
        from langchain.agents.middleware import before_model

        @before_model
        def steer_before_model(state, runtime):
            messages = read_steers()
            return {"messages": messages} if messages else None

        limits.insert(0, steer_before_model)
    if budget and not managed:
        limits.append(bound_output)
    return create_agent(middleware=limits,model=model, tools=langchain_tools(tools), system_prompt=prompt, checkpointer=saver,
                        response_format=ToolStrategy(output_schema) if output_schema else None)


def langchain_tools(tools):
    from langchain_core.tools import StructuredTool
    return [
        StructuredTool.from_function(spec.call_with_fields, name=spec.name, description=spec.description,
                                     args_schema=spec.schema)
        for spec in tools
    ]


_saver_lock = Lock()


def checkpointer():
    holder = checkpointer
    if getattr(holder, "saver", None) is None:
        with _saver_lock:
            if getattr(holder, "saver", None) is None:
                holder.saver = open_checkpointer()
    return holder.saver


def open_checkpointer():
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from finance_multiagent.data.secrets import postgres_dsn
    dsn = postgres_dsn()
    separator = "&" if "?" in dsn else "?"
    with psycopg.connect(dsn, autocommit=True) as connection:
        # PostgresSaver.setup includes concurrent index creation and schema-version inserts.
        # Blocking in pg_advisory_lock here pins the competing transaction snapshot.
        # CREATE INDEX CONCURRENTLY in saver.setup would wait forever for that snapshot.
        while not connection.execute("SELECT pg_try_advisory_lock(782512005)").fetchone()[0]:
            sleep(0.1)
        connection.execute("CREATE SCHEMA IF NOT EXISTS langgraph")
        manager = PostgresSaver.from_conn_string(dsn + separator + "options=-csearch_path%3Dlanggraph")
        saver = manager.__enter__()
        saver.setup()
    open_checkpointer.manager = manager
    return saver


class ToolCall:
    def __init__(self, name, description, schema, invoke, *, emits_own_result=False):
        self.name = name
        self.description = description
        self.schema = schema
        self.invoke = invoke
        self.emits_own_result = emits_own_result

    def call_with_fields(self, **kwargs):
        from finance_multiagent.agent.tool_events import traced_invoke

        return traced_invoke(self, kwargs)


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
    return "" if content is None else str(content)
