"""SSE replay and cancel against the running stage-3 stack."""
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import uuid

from backend_fault import kill_child, restarts, wait_restarted

ROOT = Path(__file__).resolve().parents[2]
PROJECT = os.environ["FMA_PROJECT"]
if not PROJECT.startswith("fma-stage3-"):
    raise SystemExit("choose a dedicated stage-3 acceptance project")
PORT = int(os.environ["FMA_WEB_PORT"])


def http(method, path, body=None, headers=None):
    request = Request("http://127.0.0.1:" + str(PORT) + path, method=method,
                      data=None if body is None else json.dumps(body).encode())
    request.add_header("Accept", "application/json")
    if body is not None:
        request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urlopen(request, timeout=30) as response:
            payload = response.read()
            return response.status, json.loads(payload) if payload else None
    except HTTPError as error:
        payload = error.read()
        try:
            parsed = json.loads(payload) if payload else None
        except json.JSONDecodeError:
            parsed = {"raw": payload[:200].decode("utf-8", "replace")}
        return error.code, parsed


def compose(env, *args):
    subprocess.run(["docker", "compose", "-p", PROJECT, *args], cwd=ROOT, env=env, check=True)


def wait_api():
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if http("GET", "/healthz")[0] == 200:
                return
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError("api not ready")

held = {**os.environ, "FMA_TURN_HOLD_SECONDS": "5", "FMA_MAX_CONCURRENT_TURNS": "8", "FMA_WEB_PORT": str(PORT)}
compose(held, "up", "-d", "--no-deps", "--force-recreate", "api")
wait_api()
code, workspace = http("POST", "/api/v1/workspaces", {"name": "取消 " + uuid.uuid4().hex[:6]})
assert code == 201, workspace
_, thread = http("POST", "/api/v1/threads", {"workspace_id": workspace["id"]})
key = "cancel-" + uuid.uuid4().hex
code, accepted = http("POST", f"/api/v1/threads/{thread['id']}/messages",
                      {"content": "请在开始后取消", "client_msg_id": key}, {"Idempotency-Key": key})
assert code == 202, accepted
deadline = time.monotonic() + 20
status = None
while time.monotonic() < deadline:
    status = http("GET", f"/api/v1/threads/{thread['id']}/turns")[1]["items"][0]["status"]
    if status == "running":
        break
    time.sleep(0.2)
assert status == "running", status
cancelled = http("POST", f"/api/v1/threads/{thread['id']}/cancel", {"turn_id": accepted["turn_id"]})
assert cancelled[0] == 200 and cancelled[1]["status"] == "cancelled", cancelled[1]
print("cancel", accepted["turn_id"], flush=True)

# Interrupt a real running worker in the disposable stack, then repeat startup.
_, recovery_thread = http("POST", "/api/v1/threads", {"workspace_id": workspace["id"]})
path = "/api/v1/threads/" + recovery_thread["id"]
key = "restart-" + uuid.uuid4().hex
payload = {"content": "恢复验收", "client_msg_id": key}
code, accepted = http("POST", path + "/messages", payload, {"Idempotency-Key": key})
assert code == 202
deadline = time.monotonic() + 30
while time.monotonic() < deadline:
    if http("GET", path + "/turns")[1]["items"][0]["status"] == "running":
        break
    time.sleep(0.1)
else:
    raise AssertionError("turn never reached running")
container = PROJECT + "-api-1"
previous = restarts(container)
kill_child(PROJECT, container, "worker")
wait_restarted(container, previous)
ident = uuid.UUID(accepted["turn_id"].split("_", 1)[1])
def recovery_sql(statement):
    return subprocess.check_output(["docker","compose","-p",PROJECT,"exec","-T","postgres",
                                    "psql","-XAt","-v","ON_ERROR_STOP=1","-U","finance","-d","finance","-c",statement],
                                   cwd=ROOT, text=True).strip()

# A fresh lease survives another process starting. Only expiry authorizes takeover.
assert recovery_sql(f"SELECT status FROM turns WHERE id='{ident}'") == "running"
recovery_sql(f"UPDATE turns SET heartbeat_at=now()-interval '91 seconds' WHERE id='{ident}'")
deadline = time.monotonic() + 180
while time.monotonic() < deadline:
    turn = http("GET", path + "/turns")[1]["items"][0]
    if turn["status"] == "succeeded":
        break
    assert turn["status"] in {"running","queued"}, turn
    time.sleep(.3)
assert turn["status"] == "succeeded" and turn["ended_at"]
events = recovery_sql(f"SELECT type FROM turn_events WHERE turn_id='{ident}' AND type LIKE 'turn.%' ORDER BY thread_seq")
assert events.splitlines() == ["turn.queued","turn.started","turn.queued","turn.started","turn.completed"], events
code, replay = http("POST", path + "/messages", payload, {"Idempotency-Key": key})
assert code == 202 and replay["turn_id"] == accepted["turn_id"]
print("restart verified: lease preserved until expiry, successor completed once, same-key retry returns original", accepted["turn_id"], flush=True)
compose({**os.environ, "FMA_WEB_PORT": str(PORT)}, "up", "-d", "--no-deps", "--force-recreate", "api")
print("tail ok", flush=True)
