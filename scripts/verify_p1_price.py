"""Run inside an isolated migrated local database with no competing consumers.
Use a controlled intraday clock and an HTTP MCP quote feed. No model is called.
"""

from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import json
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import select

from finance_multiagent.data.registry import McpRegistry
from finance_multiagent.db.automation import AutomationJob
from finance_multiagent.db.models import Connector
from finance_multiagent.db.session import session_factory
from finance_multiagent.core.ids import decode_id, new_uuid
from finance_multiagent.jobs.automation_worker import execute
from finance_multiagent.automation import automation_runs, automations
from finance_multiagent.workspace import workspaces
from finance_multiagent.core.clock import now
from finance_multiagent.governance.notifications import Notification


def main():
    moment = datetime.fromisoformat("2026-11-30T10:00:00+08:00")
    quote = {}

    class Feed(BaseHTTPRequestHandler):
        def do_POST(self):
            packet = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = packet["method"]
            if method.startswith("notifications/"):
                self.send_response(202)
                self.end_headers()
                return
            if method == "initialize":
                result = {"serverInfo": {"name": "acceptance", "version": "1"}}
            elif method == "tools/list":
                result = {
                    "tools": [
                        {
                            "name": "get_quote",
                            "inputSchema": {
                                "type": "object",
                                "properties": {"symbol": {"type": "string"}},
                                "required": ["symbol"],
                            },
                        }
                    ]
                }
            else:
                assert packet["params"]["arguments"]["symbol"] == "600519.SH"
                result = {"structuredContent": dict(quote)}
            body = json.dumps(
                {"jsonrpc": "2.0", "id": packet["id"], "result": result}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Feed)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        suffix = uuid4().hex[:8]
        factory = session_factory()
        with factory() as db:
            ws = workspaces.create_workspace(
                db, {"name": "盘中监控验收-" + suffix}, "price-acceptance"
            )
            row = Connector(
                id=new_uuid(),
                name="quote-" + suffix,
                display_name="可控行情",
                kind="mcp",
                transport="streamable_http",
                endpoint=f"http://127.0.0.1:{server.server_port}/",
                headers_json={},
                enabled=True,
                status="down",
                created_by="fixture",
                created_at=now(),
                updated_at=now(),
            )
            db.add(row)
            McpRegistry().handshake(db, row, commit=False)
            row.enabled_tools = ["get_quote"]
            db.commit()
            task = automations.create(
                db,
                {
                    "workspace_id": ws["id"],
                    "name": "盘中越线通知",
                    "kind": "price_alert",
                    "status": "active",
                    "schedule_cron": "0 9 * * 1-5",
                    "rule": {
                        "symbol": "600519.SH",
                        "tool": row.name + "::get_quote",
                        "metric": "change_pct",
                        "operator": "gt",
                        "threshold": 5,
                    },
                },
            )
        for minute, value, age, expected, count in [
            (0, 5, 0, "succeeded", 0),
            (1, 5.5, 0, "succeeded", 1),
            (2, 5.9, 0, "succeeded", 1),
            (3, 4.9, 0, "succeeded", 1),
            (4, 6, 0, "succeeded", 2),
            (5, 5, 10, "failed", 2),
        ]:
            at = moment + timedelta(minutes=minute)
            quote.update(
                symbol="600519.SH",
                change_pct=value,
                timestamp=(at - timedelta(minutes=age)).isoformat(),
            )
            with (
                factory() as db,
                patch(
                    "finance_multiagent.automation.automation_runs.now", return_value=at
                ),
            ):
                job = automation_runs.manual(db, task["id"], f"minute-{minute}")
            ident = decode_id("job", job["id"])
            with patch(
                "finance_multiagent.automation.automation_rules.now", return_value=at
            ):
                execute(ident)
            with factory() as db:
                result = db.get(AutomationJob, ident)
                assert result.status == expected, (result.status, result.error)
                assert result.result_json["sources"][0]["provenance_id"].startswith(
                    "prv_"
                )
                notices = db.scalars(
                    select(Notification).where(Notification.href.contains(task["id"]))
                ).all()
                assert len(notices) == count, (len(notices), count)
        with factory() as db:
            automations.remove(db, task["id"], "1")
        print(
            "PASS six time-controlled MCP observations, two threshold notifications, stale evidence retained"
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
