"""Stable tool-call identity and the 05 §18 event payload contract."""

import time
from contextvars import ContextVar
from finance_multiagent.harness.capabilities.context.history import estimate_tokens

from finance_multiagent.harness.runtime.invocations import tool_call_id
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.serialization import digest

EMIT = ContextVar("tool_event_emit", default=None)
SCOPE = ContextVar("tool_event_scope", default=None)

NEVER_EVICT = {
    "read", "write", "edit",
    "files.list",
    "files.read",
    "files.parse_pdf",
    "load_skill",
    "provenance_read",
    "fs.read",
    "fs.write",
    "fs.edit",
}


def args_hash(args):
    return digest(args or {}).removeprefix("sha256:")


def resolve_id(*, tool, args=None, turn_id=None, task_run_id=None):
    provided = tool_call_id.get()
    if provided:
        return str(provided)
    scope = str(task_run_id or turn_id or "")
    return "tc_" + digest({"scope": scope, "tool": tool, "args": args or {}})[7:23]


def public_scope(*, turn_id=None, task_run_id=None):
    fields = {}
    if turn_id is not None:
        fields["turn_id"] = encode_id("tu", turn_id)
    if task_run_id is not None:
        from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
        root = ROOT_OWNER.get()
        if root and root['run_id'] == task_run_id:
            fields['plan_run_id'] = encode_id('prun', task_run_id)
        else:
            fields["task_run_id"] = encode_id("tr", task_run_id)
    return fields


def call_fields(*, tool, agent, args=None, turn_id=None, task_run_id=None):
    ident = resolve_id(tool=tool, args=args, turn_id=turn_id, task_run_id=task_run_id)
    return {
        "tool": tool,
        "tool_call_id": ident,
        "args_hash": args_hash(args),
        "agent": agent,
        **public_scope(turn_id=turn_id, task_run_id=task_run_id),
    }


def result_fields(
    *,
    tool,
    agent,
    status,
    args=None,
    turn_id=None,
    task_run_id=None,
    duration_ms=None,
    result_summary="",
    provenance_ids=None,
    extra=None,
):
    ident = resolve_id(tool=tool, args=args, turn_id=turn_id, task_run_id=task_run_id)
    payload = {
        "tool": tool,
        "tool_call_id": ident,
        "args_hash": args_hash(args),
        "agent": agent,
        "status": status,
        "result_summary": (result_summary or "")[:500],
        "provenance_ids": list(provenance_ids or []),
        **public_scope(turn_id=turn_id, task_run_id=task_run_id),
    }
    if duration_ms is not None:
        payload["duration_ms"] = duration_ms
    if extra:
        payload.update(extra)
    return payload


def eviction_policy(tool):
    original = tool.split("::")[-1]
    return "never" if original in NEVER_EVICT or tool in NEVER_EVICT else "truncate"


def preview_parts(text, lines=5):
    body = str(text or "")
    rows = body.splitlines() or [body]
    head = "\n".join(rows[:lines])
    tail = "\n".join(rows[-lines:]) if len(rows) > lines else ""
    return head[:4000], tail[:4000]


def traced_invoke(tool, args):
    emit = EMIT.get()
    scope = SCOPE.get() or {}
    started = time.monotonic()
    if emit:
        emit("tool.call", call_fields(tool=tool.name, args=args, **scope))
    try:
        result = tool.invoke(args)
    except Exception as exc:
        if emit:
            ids = []
            if isinstance(exc, DomainError):
                ids = list((exc.details or {}).get("provenance_ids") or [])
            emit(
                "tool.result",
                result_fields(
                    tool=tool.name,
                    status="error",
                    args=args,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    result_summary=getattr(exc, "message", str(exc)),
                    provenance_ids=ids,
                    **scope,
                ),
            )
        raise
    if emit and not getattr(tool, "emits_own_result", False):
        emit(
            "tool.result",
            result_fields(
                tool=tool.name,
                status="ok",
                args=args,
                duration_ms=int((time.monotonic() - started) * 1000),
                result_summary=str(result)[:500],
                **scope,
            ),
        )
    return result
