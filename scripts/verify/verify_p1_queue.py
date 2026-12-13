"""Isolated two-worker acceptance with a deterministic OpenAI wire fixture.

Run the --serve-model mode only in a test network; point both test workers at it.
The driver expects FMA_WORKER_TURN_SLOTS=1 and FMA_MAX_CONCURRENT_TURNS=2.
It kills exactly the owning worker process in the supplied disposable Compose project.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from uuid import UUID, uuid4

import httpx


class Model(BaseHTTPRequestHandler):
    received = set()
    lock = Lock()

    def log_message(self, *_):
        pass

    def do_GET(self):
        with self.lock:
            self.send_response(200 if self.path.removeprefix("/seen/") in self.received else 404)
        self.end_headers()

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        human = [m["content"] for m in request["messages"] if m["role"] == "user"]
        last = human[-1]
        with self.lock:
            self.received.add(last)
        if last.startswith("slow-"):
            time.sleep(6)
        # Include the last two user messages to verify that a follow-up sees
        # the committed history and a steer enters the model's actual input.
        answer = " | ".join(human[-2:])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if request.get("stream") else "application/json")
        self.end_headers()
        info = {"id":"chatcmpl-fixture", "created":int(time.time()), "model":"fixture"}
        usage = {"prompt_tokens":20, "completion_tokens":5, "total_tokens":25}
        if request.get("stream"):
            for delta, stop in [({"role":"assistant","content":answer}, None), ({}, "stop")]:
                data = {**info, "object":"chat.completion.chunk",
                        "choices":[{"index":0, "delta":delta, "finish_reason":stop}]}
                if stop:
                    data["usage"] = usage
                self.wfile.write(("data: " + json.dumps(data) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
        else:
            self.wfile.write(json.dumps({**info, "object":"chat.completion", "usage":usage,
                "choices":[{"index":0, "finish_reason":"stop",
                            "message":{"role":"assistant", "content":answer}}]}).encode())


def until(probe, timeout=35):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = probe()
        if value:
            return value
        time.sleep(.15)
    raise AssertionError(f"Timed out waiting for {probe}")


def verify_claim_guards(workspace, threads):
    """Uncommitted fixtures exercise SQL admission independently of local executor capacity."""
    import os

    from finance_multiagent.infrastructure.persistence.models.models import Turn
    from finance_multiagent.infrastructure.persistence.session import session_factory
    from finance_multiagent.shared.ids import decode_id
    from finance_multiagent.shared.ids import new_uuid
    from finance_multiagent.application.conversations import runner
    from finance_multiagent.application.conversations import queue as turn_queue
    from finance_multiagent.shared.clock import now

    with session_factory()() as db:
        def insert(thread, seq, status):
            row = Turn(id=new_uuid(), workspace_id=decode_id("ws", workspace), thread_id=decode_id("th", thread),
                       seq=seq, status=status, input_json={"content":"claim fixture"}, created_at=now(),
                       heartbeat_at=now(), lease_token=uuid4() if status == "running" else None)
            db.add(row)
            db.flush()
            return row

        running = insert(threads[0], 100, "running")
        later = insert(threads[0], 101, "queued")
        free = insert(threads[1], 100, "queued")
        os.environ["FMA_MAX_CONCURRENT_TURNS"] = "1"
        assert not turn_queue.has_capacity(db, free.id)
        os.environ["FMA_MAX_CONCURRENT_TURNS"] = "2"
        assert turn_queue.has_capacity(db, free.id)
        assert not turn_queue.has_capacity(db, later.id)
        runner._succeed(db, running, "obsolete", {}, None, uuid4())
        # A stale write returned through rollback. Fixtures never become runnable.
        assert db.get(Turn, running.id) is None
        # A committed, live successor is visible to the independently managed
        # transactions used by the token publisher and the Plan creation tool.
        successor = insert(threads[1], 100, "running")
        db.commit()
        try:
            from types import SimpleNamespace
            from finance_multiagent.application.research.tools import make_plan_tool
            stale = SimpleNamespace(id=successor.id, thread_id=successor.thread_id, workspace_id=successor.workspace_id,
                                    input_json={}, skill_binding=None, lease_token=uuid4())
            for operation in (
                lambda: runner._token(stale, "obsolete", 0, stale.lease_token),
                lambda: make_plan_tool(stale, lambda: False).invoke({"execution_mode":"direct","question":"obsolete"}),
            ):
                try:
                    operation()
                except turn_queue.LeaseLost:
                    pass
                else:
                    raise AssertionError("stale executor published output or reached Plan creation")
        finally:
            db.delete(successor)
            db.commit()
    print("PASS database capacity, same-thread serialization, stale token/Plan/terminal writes against a running successor")


def verify_cold_start(project):
    # Separate fresh database lets both worker processes install checkpoint tables
    # and discover the same empty builtin catalog without interfering with UI tests.
    database = "p1_cold_" + uuid4().hex
    pg = project + "-postgres-1"
    subprocess.run(["docker","exec",pg,"createdb","-U","finance",database], check=True, timeout=10)
    try:
        schema = subprocess.check_output(["docker","exec",pg,"pg_dump","-U","finance","-d","finance",
                                          "-t","public.connectors","--schema-only"], timeout=10)
        subprocess.run(["docker","exec","-i",pg,"psql","-qX","-v","ON_ERROR_STOP=1","-U","finance","-d",database],
                       input=schema, check=True, capture_output=True, timeout=10)
        boot = ("from finance_multiagent.application.runtime import checkpointer; "
                "from finance_multiagent.application.sources.connectors import ensure_builtins; "
                "from finance_multiagent.infrastructure.persistence.session import session_factory; "
                "checkpointer(); db=session_factory()(); ensure_builtins(db); db.close()")
        def worker(number):
            subprocess.run(["docker","exec","-e","POSTGRES_DB="+database,project+f"-api-{number}",
                            "python","-c",boot], check=True, timeout=45)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(worker, [1,2]))
        counts = subprocess.check_output(["docker","exec",pg,"psql","-XAt","-U","finance","-d",database,"-c",
                                         "SELECT count(*), count(distinct name) FROM connectors"], text=True).strip()
        assert counts == "3|3", counts
    finally:
        subprocess.run(["docker","exec",pg,"dropdb","--force","-U","finance",database], check=True, timeout=10)
    print("PASS simultaneous cold checkpoint setup and one row per builtin connector", flush=True)


def verify(project, port, model_port):
    if not project.startswith("fma-p1-"):
        raise ValueError("This force-stop test requires an isolated fma-p1- Compose project.")
    verify_cold_start(project)
    api = httpx.Client(base_url=f"http://127.0.0.1:{port}/api/v1", timeout=10, trust_env=False)
    fixture = httpx.Client(base_url=f"http://127.0.0.1:{model_port}", timeout=3, trust_env=False)
    suffix = uuid4().hex[:8]

    def post(path, body):
        return api.post(path, json=body).raise_for_status().json()

    def docker(*args):
        return subprocess.check_output(["docker", *args], encoding="utf8").strip()

    def sql(query):
        return docker("exec", project+"-postgres-1", "psql", "-XAt", "-U", "finance", "-d", "finance", "-c", query)

    def turn_id(public):
        return str(UUID(public.split("_")[1]))

    workspace = post("/workspaces", {"name":"Worker acceptance "+suffix})["id"]
    threads = [post("/threads", {"workspace_id":workspace})["id"] for _ in range(3)]

    def message(index, content):
        return post(f"/threads/{threads[index]}/messages", {"client_msg_id":uuid4().hex, "content":content})["turn_id"]

    def status(index, ident):
        rows = api.get(f"/threads/{threads[index]}/turns").raise_for_status().json()["items"]
        return next(r["status"] for r in rows if r["id"] == ident)

    def succeeded(index, ident):
        value = status(index, ident)
        assert value not in {"failed","cancelled"}, (ident,value)
        return value == "succeeded"

    def messages(index):
        return api.get(f"/threads/{threads[index]}/messages").raise_for_status().json()["items"]

    print(docker("exec", project+"-api-1", "python", "/app/scripts/verify/verify_p1_queue.py",
                 "--verify-claims", workspace, *threads), flush=True)
    first = message(0, "slow-first-"+suffix)
    other = message(1, "slow-other-"+suffix)
    until(lambda: fixture.get("/seen/slow-first-"+suffix).status_code == 200)
    until(lambda: fixture.get("/seen/slow-other-"+suffix).status_code == 200)
    queued = message(0, "followup-"+suffix)
    cancelled = message(0, "cancel-this-"+suffix)
    waiting = message(2, "third-"+suffix)
    assert [status(0, queued),status(2,waiting)] == ["queued","queued"]
    assert post(f"/threads/{threads[0]}/cancel", {"turn_id":cancelled})["status"] == "cancelled"
    steer = {"client_msg_id":uuid4().hex, "content":"steer-"+suffix, "turn_id":first}
    sent = post(f"/threads/{threads[0]}/steer", steer)
    assert post(f"/threads/{threads[0]}/steer", steer)["steer_id"] == sent["steer_id"]
    assert sent["status"] == "received"
    for i, ident in [(0,first),(1,other),(0,queued),(2,waiting)]:
        until(lambda: succeeded(i, ident))
    history = messages(0)
    assert next(r["content"] for r in history if r["turn_id"] == first and r["role"] == "assistant") == (
        "slow-first-"+suffix+" | steer-"+suffix)
    assert next(r["content"] for r in history if r["turn_id"] == queued and r["role"] == "assistant") == (
        "steer-"+suffix+" | followup-"+suffix)
    assert post(f"/threads/{threads[0]}/steer", steer)["status"] == "applied"
    assert api.post(f"/threads/{threads[0]}/steer", json={**steer,"client_msg_id":uuid4().hex}).status_code == 409
    print("PASS concurrent workers, FIFO, queued cancellation, global limit, late steer, replay and checkpoint history", flush=True)

    crash = message(2, "slow-crash-"+suffix)
    until(lambda: fixture.get("/seen/slow-crash-"+suffix).status_code == 200)
    ident = turn_id(crash)
    owner = sql(f"SELECT payload->>'worker' FROM turn_events WHERE turn_id='{ident}' AND type='turn.started'")
    token = sql(f"SELECT lease_token FROM turns WHERE id='{ident}'")
    container = docker("inspect", "-f", "{{.Name}}", owner).lstrip("/")
    assert docker("inspect", "-f", '{{index .Config.Labels "com.docker.compose.project"}}', container) == project
    assert docker("inspect", "-f", '{{index .Config.Labels "com.docker.compose.service"}}', container) == "api"
    from backend_fault import kill_child
    # Keep the owning replica offline until the other replica has recovered its turn.
    docker("update", "--restart=no", container)
    try:
        kill_child(project, container, "worker")
        until(lambda: docker("inspect", "-f", "{{.State.Running}}", container) == "false", timeout=45)
        # Advance just the dead worker's lease clock; the other replica performs the normal expiry scan.
        sql(f"UPDATE turns SET heartbeat_at=now()-interval '91 seconds' WHERE id='{ident}' AND lease_token='{token}'")
        until(lambda: sql(f"SELECT status FROM turns WHERE id='{ident}'") == "succeeded", timeout=45)
        attempts = sql(f"SELECT count(distinct payload->>'worker') FROM turn_events WHERE turn_id='{ident}' AND type='turn.started'")
        assert attempts == "2" and sql(f"SELECT lease_token FROM turns WHERE id='{ident}'") != token
        assert sql(f"SELECT count(*) FROM turn_events WHERE turn_id='{ident}' AND type='turn.completed'") == "1"
        # A delayed original executor must not replace the successful result.
        late_write = """from uuid import UUID
from finance_multiagent.infrastructure.persistence.models.models import Turn
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.application.conversations.runner import _succeed
import sys
with session_factory()() as s:
    row = s.get(Turn, UUID(sys.argv[1]))
    answer = row.answer_json
    _succeed(s, row, 'obsolete answer', {}, None, UUID(sys.argv[2]))
    assert s.get(Turn, row.id, populate_existing=True).answer_json == answer
"""
        docker("exec", next(name for name in (project+"-api-1", project+"-api-2") if name != container), "python", "-c", late_write, ident, token)
    finally:
        docker("update", "--restart=unless-stopped", container)
        docker("start", container)
    print("PASS killed owning worker, different replica reclaimed the expired lease, one terminal answer", flush=True)


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--verify-claims", nargs=4)
    p.add_argument("--serve-model", action="store_true")
    p.add_argument("--project", default="fma-p1-queue1130")
    p.add_argument("--port", type=int, default=18732)
    p.add_argument("--model-port", type=int, default=18733)
    args = p.parse_args()
    if args.verify_claims:
        verify_claim_guards(args.verify_claims[0], args.verify_claims[1:])
    elif args.serve_model:
        ThreadingHTTPServer(("0.0.0.0", 8099), Model).serve_forever()
    else:
        verify(args.project, args.port, args.model_port)

