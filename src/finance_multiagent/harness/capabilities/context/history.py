"""Token estimation and untrusted text boundaries."""
from math import ceil

def estimate_tokens(text):
    return ceil(len(str(text)) / 1.8) if text else 0

def wrap_untrusted(source, text, max_tokens=40000):
    body = str(text or "")
    body = body.replace("<untrusted", "< untrusted").replace("</untrusted>", "< /untrusted>")
    limit = int(max_tokens * 1.8)
    truncated = len(body) > limit
    if truncated:
        body = body[:limit]
    return f'<untrusted source="{source}">\n{body}\n</untrusted>'

import json
from contextvars import ContextVar
from finance_multiagent.harness.core.messages import SystemMessage, messages_to_dict, from_wire, to_wire
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.harness.capabilities.telemetry.service import estimate_tokens as event_tokens

on_compacted = ContextVar("on_compacted", default=None)

def _size(message):
    content = message.content if isinstance(message.content, str) else json.dumps(message.content, ensure_ascii=False)
    calls = getattr(message, "tool_calls", ())
    if calls:
        content += json.dumps(calls, ensure_ascii=False)
    # Count CJK conservatively and allow for message framing.
    return 8 + len(content.encode("utf8")) // 3


def _text(message):
    content = message.content if isinstance(getattr(message, "content", ""), str) else json.dumps(message.content, ensure_ascii=False)
    return content or ""


def compact(messages, thread_key, summarize, archive, *, window=200000, reserve=4096):
    trigger = max(4000, min(int(0.6 * window), 120000) - reserve)
    sizes = [_size(m) for m in messages]
    if sum(sizes) <= trigger:
        return messages
    static = [m for m in messages if m.type == "system" and m.name != "context_summary"]
    history = [m for m in messages if m.type != "system"]
    turns = [i for i, m in enumerate(history) if m.type == "human"]
    if not turns:
        raise DomainError("context_overflow", "上下文缺少可安全保留的当前请求")
    boundary = turns[-1]
    kept = sum(map(_size, history[boundary:]))
    budget = min(max(20000, int(window * 0.15)), trigger // 2)
    for start in reversed(turns[:-1]):
        extra = sum(map(_size, history[start:boundary]))
        if kept + extra > budget:
            break
        kept += extra
        boundary = start
    if kept + sum(map(_size, static)) > window - reserve:
        raise DomainError("context_overflow", "当前请求及工具结果超出上下文窗口")
    old = history[:boundary]
    if not old:
        if sum(sizes) > window - reserve:
            raise DomainError("context_overflow", "当前请求与历史摘要超出上下文窗口")
        return messages
    raw = json.dumps(messages_to_dict(old), ensure_ascii=False, default=str)
    archive_path = archive(thread_key, raw)
    prior = " ".join(str(m.content) for m in messages if m.type == "system" and m.name == "context_summary")
    mode = "summary"
    try:
        summary = summarize(raw)
    except Exception:
        mode = "truncate"
        summary = "[context_truncated] 旧消息已保存在工作区会话记录中。"
    marker = SystemMessage(content=(prior[-1800:] + "\n" + summary[:6000]).strip(), name="context_summary")
    if sum(map(_size, static)) + _size(marker) + kept > window - reserve:
        mode = "truncate"
        marker = SystemMessage(content="[context_truncated]", name="context_summary")
    if kept + sum(map(_size, static)) + _size(marker) > window - reserve:
        raise DomainError("context_overflow", "当前请求超过模型上下文窗口")
    revised = [*static, marker, *history[boundary:]]
    hook = on_compacted.get()
    if hook:
        hook(
            {
                "mode": mode,
                "before_tokens": event_tokens("".join(_text(m) for m in messages)),
                "after_tokens": event_tokens("".join(_text(m) for m in revised)),
                "summary_path": str(archive_path),
            }
        )
    return revised


def _groups(messages):
    groups = []
    for msg in messages:
        if msg.type == "human" or not groups:
            groups.append([])
        groups[-1].append(msg)
    return groups


def _calls(messages):
    expected, received = set(), set()
    for msg in messages:
        expected.update(call["id"] for call in (getattr(msg, "tool_calls", None) or ()) if call.get("id"))
        if msg.type == "tool" and getattr(msg, "tool_call_id", None):
            received.add(msg.tool_call_id)
    return expected, received


def model_history(messages, *, budget, shrink):
    if not shrink and sum(map(_size, messages)) <= budget:
        return list(messages)
    groups = _groups(messages)
    expected, received = _calls(messages)
    must_keep = expected - received
    preserved = []
    for index, group in enumerate(groups):
        requests, replies = _calls(group)
        if index == len(groups)-1 or must_keep & requests or any(msg.type == "system" for msg in group):
            preserved.extend(group)
    # A call/response pair spanning two unusual turns stays intact through compaction.
    requests, replies = _calls(preserved)
    if ((requests - replies) & received) or (replies - requests):
        preserved = list(messages)
    if sum(map(_size, preserved)) > budget:
        raise DomainError("context_overflow", "当前目标或未结算工具消息超过模型输入预算")
    return preserved


def _fragment_history(messages, fragments, budget, shrink):
    from .service import allocate
    def prepare_history(values, limit):
        revised = model_history([from_wire(m) for m in values], budget=limit, shrink=shrink)
        return [to_wire(m) for m in revised]
    return [from_wire(m) for m in allocate(fragments, [to_wire(m) for m in messages],
        budget=budget, cost=lambda m: _size(from_wire(m)), prepare_history=prepare_history)]


