"""Conversational creation is draft-only; activation is an explicit user action."""

import json

from finance_multiagent.agent.runtime import ToolCall, TurnCancelled
from finance_multiagent.db.session import session_factory
from ..core.domain import DomainError
from finance_multiagent.events.store import lock_thread
from ..core.ids import encode_id
from finance_multiagent.automation import automations
from finance_multiagent.services import turn_queue
from .automation_rules import list_sources
from finance_multiagent.services.task_graph import digest

FIELDS = {
    "name": {"type": "string"},
    "kind": {"type": "string", "enum": sorted(automations.KINDS)},
    "schedule_cron": {"type": "string", "description": "五字段 cron，分钟级"},
    "timezone": {"type": "string"},
    "instructions": {"type": "string"},
    "symbol": {"type": "string", "description": "沪深标的，如 600519.SH"},
    "keywords": {"type": "array", "items": {"type": "string"}},
    "metric": {"type": "string", "enum": ["price", "change_pct"]},
    "operator": {"type": "string", "enum": ["gte", "gt", "lte", "lt"]},
    "threshold": {"type": "number"},
}


def draft_tool(turn, token):
    workspace = encode_id("ws", turn.workspace_id)

    def create_draft(args):
        kind = args.get("kind")
        rule = {
            key: args[key]
            for key in ("symbol", "keywords", "metric", "operator", "threshold")
            if key in args
        }
        data = {
            key: args[key]
            for key in ("name", "kind", "schedule_cron", "timezone", "instructions")
            if key in args
        }
        try:
            with session_factory()() as db:
                lock_thread(db, turn.thread_id)
                if turn_queue.check_lease(db, turn.id, token):
                    raise TurnCancelled()
                sources = [
                    s["tool"]
                    for s in list_sources(db, workspace)["items"]
                    if kind in s["kinds"]
                ]
                if len(sources) == 1:
                    rule["tool"] = sources[0]
                data.update(status="draft", workspace_id=workspace, rule=rule)
                key = f"chat-{turn.id.hex}-{digest(args)}"
                draft = automations.create(db, data, idempotency_key=key)
            return json.dumps(
                {
                    "href": "#/automations/" + draft["id"],
                    "status": "draft",
                    "name": draft["name"],
                    "schedule_cron": draft["schedule_cron"],
                    "timezone": draft["timezone"],
                    "rule": draft["rule"],
                    "audience": draft["audience"],
                },
                ensure_ascii=False,
            )
        except DomainError as exc:
            return json.dumps(
                {"error": exc.code, "message": exc.message}, ensure_ascii=False
            )

    return ToolCall(
        "automation_draft",
        "为用户提议的周期推送或监控创建待确认草稿，并返回管理页面地址。",
        {
            "type": "object",
            "properties": FIELDS,
            "required": ["name", "kind", "schedule_cron"],
        },
        create_draft,
    )
