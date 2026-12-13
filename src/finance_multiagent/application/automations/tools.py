"""Conversational creation is draft-only; activation is an explicit user action."""

import json

from finance_multiagent.harness.tools.adapter import CallableTool as ToolCall
from finance_multiagent.harness.runtime.launcher import TurnCancelled
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.infrastructure.events.streams import lock_thread
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.application.automations import service as automations
from finance_multiagent.application.conversations import queue as turn_queue
from finance_multiagent.application.automations.schemas import TaskSpec
from finance_multiagent.shared.serialization import digest


def draft_tool(turn, token):
    workspace = encode_id("ws", turn.workspace_id)

    def create_draft(args):
        data = dict(args)
        try:
            with session_factory()() as db:
                lock_thread(db, turn.thread_id)
                if turn_queue.check_lease(db, turn.id, token):
                    raise TurnCancelled()
                data.update(status="draft", workspace_id=workspace)
                key = f"chat-{turn.id.hex}-{digest(args)}"
                draft = automations.create(db, data, idempotency_key=key)
            return json.dumps(
                {
                    "href": "#/automations/" + draft["id"],
                    "status": "draft",
                    "name": draft["name"],
                },
                ensure_ascii=False,
            )
        except DomainError as exc:
            return json.dumps(
                {"error": exc.code, "message": exc.message}, ensure_ascii=False
            )

    return ToolCall(
        "automation_draft",
        "创建定时任务草稿，返回链接供用户确认后启用。每次新开对话发送 instructions。"
        "中国时间，schedule_config 必填 time (HH:mm)，once 加 date (YYYY-MM-DD)，"
        "weekly 加 weekdays (1 到 7 的数组)，monthly 加 day (1 到 31)。"
        "end_type 为 date 时填 end_date，为 count 时填 max_runs。",
        TaskSpec.model_json_schema(),
        create_draft,
    )
