"""Verify the 90-second lease in an isolated, running P0 Compose project."""
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.request import Request, urlopen
from uuid import UUID, uuid4


def main():
    project = os.environ["FMA_PROJECT"]
    if not project.startswith("fma-stage3-"):
        raise SystemExit("choose a dedicated stage-3 acceptance project")
    base = f"http://127.0.0.1:{int(os.environ['FMA_WEB_PORT'])}/api/v1"
    root = Path(__file__).resolve().parents[2]

    def post(path, payload):
        req = Request(base + path, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=20) as response:
            return json.load(response)

    def sql(statement):
        return subprocess.check_output(
            ["docker", "compose", "-p", project, "exec", "-T", "postgres", "psql", "-XAt",
             "-v", "ON_ERROR_STOP=1", "-U", "finance", "-d", "finance", "-c", statement],
            cwd=root, encoding="utf-8",
        ).strip()

    ws = post("/workspaces", {"name": "心跳验收 " + uuid4().hex[:8]})
    thread = post("/threads", {"workspace_id": ws["id"]})
    wid = UUID(ws["id"].split("_")[1])
    tid = UUID(thread["id"].split("_")[1])
    turn = uuid4()
    # A newly created fixture simulates a lost execution without restarting the worker.
    sql(f"""INSERT INTO turns(id,workspace_id,thread_id,seq,status,input_json,started_at,heartbeat_at)
            VALUES ('{turn}','{wid}','{tid}',1,'running',
                    '{{"kind":"text","content":"Reply only OK"}}',now(),now())""")
    time.sleep(7)
    events = f"SELECT type FROM turn_events WHERE turn_id='{turn}' ORDER BY thread_seq"
    assert not sql(events), "fresh lease was rescheduled"
    sql(f"UPDATE turns SET heartbeat_at=now()-interval '91 seconds' WHERE id='{turn}'")
    for _ in range(60):
        observed = sql(events).splitlines()
        if "turn.started" in observed:
            break
        time.sleep(0.5)
    assert observed[:2] == ["turn.queued", "turn.started"], observed
    assert observed.count("turn.queued") == observed.count("turn.started") == 1
    print(f"Recovered stale tu_{turn.hex} once; fresh lease preserved.")


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
