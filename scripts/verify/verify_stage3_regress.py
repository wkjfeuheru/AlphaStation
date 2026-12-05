"""Stage 1/2 regressions and stage-3 recovery checks against an already running stage-3 stack."""
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import uuid
import http.client as http_client

ROOT = Path(__file__).resolve().parents[2]
PROJECT = os.environ["FMA_PROJECT"]
PORT = int(os.environ["FMA_WEB_PORT"])


def http(method, path, body=None, headers=None, raw=False):
    data = None if body is None or raw else json.dumps(body).encode()
    request = Request("http://127.0.0.1:" + str(PORT) + path, method=method, data=body if raw else data)
    request.add_header("Accept", "application/json")
    if body is not None and not raw:
        request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urlopen(request, timeout=30) as response:
            payload = response.read()
            parsed = payload if raw else (json.loads(payload) if payload else None)
            return response.status, parsed, response.headers
    except HTTPError as error:
        payload = error.read()
        return error.code, payload if raw else (json.loads(payload) if payload else None), error.headers


def compose(*args, env):
    subprocess.run(["docker", "compose", "-p", PROJECT, *args], cwd=ROOT, env=env, check=True)


base = os.environ.copy()
code, workspace, _ = http("POST", "/api/v1/workspaces", {"name": "回归 " + uuid.uuid4().hex[:8]})
assert code == 201, workspace
ws = workspace["id"]
_, thread, _ = http("POST", "/api/v1/threads", {"workspace_id": ws, "title": "回归会话"})
for path, field in [(f"/api/v1/workspaces/{ws}", "goal"), (f"/api/v1/threads/{thread['id']}", "title")]:
    version = http("GET", path)[1]["version"]
    barrier = threading.Barrier(2)

    def edit(value, version=version, path=path, field=field):
        barrier.wait()
        return http("PATCH", path, {field: value}, {"If-Match": str(version)})[0]

    with ThreadPoolExecutor(2) as pool:
        statuses = list(pool.map(edit, (f"A-{uuid.uuid4().hex[:4]}", f"B-{uuid.uuid4().hex[:4]}")))
    assert sorted(statuses) == [200, 409], (path, statuses)
print("concurrent edit", flush=True)

for root in ("/opt/not-mounted", "/mnt/readonly", "/workspaces"):
    code, body, _ = http("POST", "/api/v1/workspaces", {"name": "根 " + uuid.uuid4().hex[:6], "root_path": root})
    assert code == 422 and body["error"]["code"] == "workspace_root_invalid", (root, code, body)
print("root isolation", flush=True)

file_id = os.getenv("FMA_STAGE3_FILE_ID", "file_01a221da3c397d56a472eaddfe5479c7")
expected = "f7c6f3b510ca3ceaaa30d5eae57909c24ee2fc08ca2d4441075c578a074bdb48"
code, content, _ = http("GET", "/api/v1/files/" + file_id + "/content", raw=True)
assert code == 200 and hashlib.sha256(content).hexdigest() == expected
print("historical file", file_id, flush=True)

prefix = "页" + uuid.uuid4().hex[:6]
created = []
for index in range(201):
    code, row, _ = http("POST", "/api/v1/workspaces", {"name": f"{prefix}-{index:03d}"})
    assert code == 201, row
    created.append(row["id"])
seen = []
cursor = None
while True:
    path = "/api/v1/workspaces?limit=200" + (("&cursor=" + cursor) if cursor else "")
    page = http("GET", path)[1]
    seen.extend(item["id"] for item in page["items"] if item["name"].startswith(prefix))
    cursor = page["next_cursor"]
    if not cursor:
        break
assert seen == list(reversed(created)) or set(seen) == set(created)
assert len(seen) == len(set(seen)) == 201
print("pagination", len(seen), "pages continued past 200", flush=True)

conn = http_client.HTTPConnection("127.0.0.1", PORT, timeout=4)
history = os.getenv("FMA_STAGE3_THREAD_ID", "th_01a221d99ee37aba9ee403abb68ee2e7")
conn.request("GET", f"/api/v1/threads/{history}/events", headers={"Last-Event-ID": "1"})
response = conn.getresponse()
chunk = b""
while b"turn." not in chunk and len(chunk) < 4000:
    piece = response.fp.readline()
    if not piece:
        break
    chunk += piece
text = chunk.decode()
assert "id: " in text and "event: " in text
print("sse", text.replace("\n", " | "), flush=True)
conn.close()

held = {**base, "FMA_TURN_HOLD_SECONDS": "5", "FMA_MAX_CONCURRENT_TURNS": "8", "FMA_WEB_PORT": str(PORT)}
compose("up", "-d", "--no-deps", "--force-recreate", "--wait", "api", "job-worker", env=held)
_, busy, _ = http("POST", "/api/v1/threads", {"workspace_id": ws})
key = "cancel-" + uuid.uuid4().hex
code, accepted, _ = http("POST", f"/api/v1/threads/{busy['id']}/messages",
                         {"content": "请在开始后取消", "client_msg_id": key}, {"Idempotency-Key": key})
assert code == 202, accepted
deadline = time.monotonic() + 20
status = None
while time.monotonic() < deadline:
    row = http("GET", f"/api/v1/threads/{busy['id']}/turns")[1]["items"][0]
    status = row["status"]
    if status == "running":
        break
    time.sleep(0.2)
assert status == "running", status
cancelled = http("POST", f"/api/v1/threads/{busy['id']}/cancel", {"turn_id": accepted["turn_id"]})
assert cancelled[0] == 200 and cancelled[1]["status"] == "cancelled", cancelled[1]
print("cancel", accepted["turn_id"], flush=True)
compose("up", "-d", "--no-deps", "--force-recreate", "--wait", "api", "job-worker", env={**base, "FMA_WEB_PORT": str(PORT)})
print("regression ok", flush=True)
