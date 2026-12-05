"""Exercise a disposable stage-3 Compose project and leave it running for review."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import uuid

ROOT = Path(__file__).resolve().parents[2]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--project", required=True)
parser.add_argument("--port", required=True, type=int)
parser.add_argument("--already-started", action="store_true")
args = parser.parse_args()
if not re.fullmatch(r"fma-stage3-[a-z0-9-]+", args.project):
    parser.error("use a dedicated fma-stage3-* project")

env = {**os.environ, "FMA_WEB_PORT": str(args.port), "FMA_MAX_CONCURRENT_TURNS": "8", "FMA_TURN_HOLD_SECONDS": "4"}
prefix = ["docker", "compose", "-p", args.project]


def run(command, data=None, capture=True, check=True):
    result = subprocess.run(command, input=data, cwd=ROOT, env=env, check=check,
                            stdout=subprocess.PIPE if capture else None, stderr=subprocess.STDOUT if capture else None)
    return (result.stdout or b"").decode("utf-8").strip() if capture else ""


def compose(*command, data=None, capture=True, check=True):
    return run(prefix + list(command), data=data, capture=capture, check=check)


def psql(sql):
    return compose("exec", "-T", "postgres", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
                   "-U", "finance", "-d", "finance", data=sql.encode())


def http(method, path, body=None, headers=None, raw=None):
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    request = Request("http://127.0.0.1:" + str(args.port) + path, method=method, data=data)
    request.add_header("Accept", "application/json")
    if body is not None and raw is None:
        request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urlopen(request, timeout=30) as response:
            payload = response.read()
            return response.status, json.loads(payload) if payload else None, response.headers
    except HTTPError as error:
        payload = error.read()
        return error.code, json.loads(payload) if payload else None, error.headers


def wait_ready():
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        try:
            _, body, _ = http("GET", "/readyz")
            if body and all(body.get("checks", {}).get(name) == "ok" for name in ("postgres", "redis", "minio")):
                assert http("GET", "/healthz")[1]["status"] == "ok"
                print("readiness", json.dumps(body, ensure_ascii=False), flush=True)
                return body
        except (URLError, OSError, ValueError, TypeError):
            pass
        time.sleep(2)
    raise RuntimeError("local services did not become ready")


def post_message(thread_id, content, key, attachments=None):
    payload = {"content": content, "client_msg_id": key}
    if attachments:
        payload["attachments"] = attachments
    return http("POST", f"/api/v1/threads/{thread_id}/messages", payload, {"Idempotency-Key": key})


def wait_idle():
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if psql("SELECT count(*) FROM turns WHERE status IN ('queued','running')") == "0":
            return
        time.sleep(0.4)
    raise RuntimeError("turns stayed active")


def upload(workspace_id, filename, payload):
    boundary = "----fma"
    form = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"workspace_id\"\r\n\r\n{workspace_id}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
        "Content-Type: text/markdown\r\n\r\n"
    ).encode() + payload + f"\r\n--{boundary}--\r\n".encode()
    return http("POST", "/api/v1/files", raw=form, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})


if not args.already_started:
    for kind in ("container", "volume", "network"):
        listed = run(["docker", kind, "ls", *(["-a"] if kind == "container" else []), "-q",
                      "--filter", "label=com.docker.compose.project=" + args.project])
        if listed:
            raise SystemExit("existing " + kind + "; choose a fresh project")
    compose("up", "-d", "--build", capture=False)
else:
    compose("up", "-d", "--no-deps", "--force-recreate", "api", "job-worker", capture=False)
ready = wait_ready()
assert psql("SELECT version_num FROM alembic_version") == "0006_turn_leases"
counts = psql("""SELECT (SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_name<>'alembic_version'),
 (SELECT count(*) FROM information_schema.columns WHERE table_schema='public' AND table_name<>'alembic_version'),
 (SELECT count(*) FROM pg_indexes WHERE schemaname='public' AND tablename<>'alembic_version')""")
assert counts == "28|397|110", counts
print("public schema unchanged", counts, flush=True)

_, workspace, _ = http("POST", "/api/v1/workspaces", {"name": "阶段三 " + uuid.uuid4().hex[:8]})
workspace_id = workspace["id"]
_, other, _ = http("POST", "/api/v1/workspaces", {"name": "隔离 " + uuid.uuid4().hex[:8]})
_, thread, _ = http("POST", "/api/v1/threads", {"workspace_id": workspace_id, "title": "验收会话"})
thread_id = thread["id"]
key = "idem-" + uuid.uuid4().hex
status, body, _ = post_message(thread_id, "只回复一个词：收到", key)
assert status == 202, body
status, again, headers = post_message(thread_id, "只回复一个词：收到", key)
assert status == 202 and again["turn_id"] == body["turn_id"] and headers.get("Idempotent-Replay") == "true", again
status, conflict, _ = post_message(thread_id, "另一条内容", key)
assert status == 409 and conflict["error"]["code"] == "idempotency_conflict", conflict

_, second, _ = http("POST", "/api/v1/threads", {"workspace_id": workspace_id})
results = []
barrier = threading.Barrier(2)

def post(path_id, content, idem):
    barrier.wait()
    results.append(post_message(path_id, content, idem)[0])

pair = [threading.Thread(target=post, args=(second["id"], "并发甲", "a-" + uuid.uuid4().hex)),
        threading.Thread(target=post, args=(second["id"], "并发乙", "b-" + uuid.uuid4().hex))]
for item in pair:
    item.start()
for item in pair:
    item.join()
assert sorted(results) == [202, 202], results
print("same-thread queued", results, flush=True)
wait_idle()

env["FMA_MAX_CONCURRENT_TURNS"] = "1"
compose("up", "-d", "--no-deps", "--force-recreate", "api", "job-worker", capture=False)
wait_ready()
_, left_thread, _ = http("POST", "/api/v1/threads", {"workspace_id": workspace_id})
_, right_thread, _ = http("POST", "/api/v1/threads", {"workspace_id": workspace_id})
busy = []
gate = threading.Barrier(2)

def fire(thread_public, idem):
    gate.wait()
    busy.append(post_message(thread_public, "占住并发槽", idem)[0])

jobs = [threading.Thread(target=fire, args=(left_thread["id"], "c-" + uuid.uuid4().hex)),
        threading.Thread(target=fire, args=(right_thread["id"], "d-" + uuid.uuid4().hex))]
for item in jobs:
    item.start()
for item in jobs:
    item.join()
assert sorted(busy) == [202, 202], busy
print("global capacity queued", busy, flush=True)
wait_idle()
env["FMA_MAX_CONCURRENT_TURNS"] = "8"
env.pop("FMA_TURN_HOLD_SECONDS", None)
compose("up", "-d", "--no-deps", "--force-recreate", "api", "job-worker", capture=False)
wait_ready()

status, missing, _ = post_message(thread_id, "引用不存在的附件", "missing-" + uuid.uuid4().hex, ["file_does_not_exist"])
assert status == 404 and missing["error"]["code"] == "not_found", missing
uploaded = upload(workspace_id, "note.md", b"stage3 attachment")
assert uploaded[0] == 201, uploaded[1]
_, outsider, _ = http("POST", "/api/v1/threads", {"workspace_id": other["id"]})
status, foreign, _ = post_message(outsider["id"], "跨工作区附件", "foreign-" + uuid.uuid4().hex, [uploaded[1]["id"]])
assert status == 404 and foreign["error"]["code"] == "not_found", foreign
print("attachment isolation", uploaded[1]["id"], uploaded[1]["sha256"], flush=True)

deadline = time.monotonic() + 120
terminal = None
while time.monotonic() < deadline:
    _, page, _ = http("GET", f"/api/v1/threads/{thread_id}/messages")
    assistant = [item for item in page["items"] if item["role"] == "assistant"]
    if assistant:
        terminal = assistant[0]
        break
    time.sleep(1)
assert terminal, "turn did not reach a terminal assistant message"
if not next(item["model_name"] for item in http("GET", "/api/v1/settings/models")[1] if item["tier"] == "standard"):
    assert terminal["status"] == "failed" and "云端模型未配置" in terminal["content"], terminal
raw = thread_id.split("_", 1)[1]
dashed = f"{raw[0:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"
rows = [line for line in psql(
    "SELECT thread_seq::text || ':' || type FROM turn_events WHERE thread_id = '" + dashed + "' ORDER BY thread_seq"
).splitlines() if line]
numbers = [int(line.split(":", 1)[0]) for line in rows]
assert numbers == list(range(1, len(numbers) + 1)) and len(numbers) >= 2, rows
print("events", rows, flush=True)
connectors = http("GET", "/api/v1/connectors")[1]
encoded = json.dumps(connectors, ensure_ascii=False)
assert "token" not in encoded and "api_key" not in encoded and "KEY" not in encoded
print("connectors", json.dumps([{"id": item["id"], "status": item["status"], "enabled": item["enabled"]} for item in connectors["items"]], ensure_ascii=False), flush=True)
print("terminal", terminal["status"], terminal.get("data_status"), flush=True)
models = http("GET", "/api/v1/settings/models")[1]
assert [item["tier"] for item in models] == ["fast", "standard", "strong"]
assert "api_key" not in json.dumps(models)
print("models", json.dumps([{"tier": item["tier"], "configured": bool(item["model_name"]), "status": item["status"]} for item in models], ensure_ascii=False), flush=True)
print("external", {name: ready["checks"][name] for name in ("model", "data_gateway", "knowledge")}, flush=True)
print("workspace", workspace_id, "thread", thread_id, "turn", body["turn_id"], flush=True)
print("open", f"http://127.0.0.1:{args.port}/#/workspace/{workspace_id}?thread={thread_id}", flush=True)
