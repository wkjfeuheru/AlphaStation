"""Exercise a disposable stage-2 Compose project; leave it running for review."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
from threading import Barrier
import re
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
import uuid

from stage_schema import verify_schema

ROOT = Path(__file__).resolve().parents[2]
BASELINE_SQL = ROOT / "src/finance_multiagent/infrastructure/persistence/migrations/versions/0001_p0_baseline.sql"
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--project", required=True, help="dedicated project starting with fma-stage2-")
parser.add_argument("--port", required=True, type=int)
parser.add_argument("--already-started", action="store_true")
args = parser.parse_args()
if not re.fullmatch(r"fma-stage2-[a-z0-9-]+", args.project):
    parser.error("use a dedicated fma-stage2-* project")

writable = ROOT / "var" / args.project / "bind-ok"
readonly = ROOT / "var" / args.project / "bind-ro"
writable.mkdir(parents=True, exist_ok=True)
readonly.mkdir(parents=True, exist_ok=True)
for name in ("ok", "old", "new"):
    (writable / name).mkdir(exist_ok=True)
env = {
    **os.environ,
    "FMA_WEB_PORT": str(args.port),
    "FMA_BIND_WRITABLE": str(writable),
    "FMA_BIND_READONLY": str(readonly),
}
prefix = ["docker", "compose", "-p", args.project]


def run(command, data=None, capture=True, check=True):
    result = subprocess.run(command, input=data, cwd=ROOT, env=env, check=check,
                            stdout=subprocess.PIPE if capture else None, stderr=subprocess.STDOUT if capture else None)
    return (result.stdout or b"").decode("utf-8").strip() if capture else ""


def compose(*command, data=None, capture=True, check=True):
    return run(prefix + list(command), data=data, capture=capture, check=check)


def psql(sql, db="finance"):
    return compose("exec", "-T", "postgres", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
                   "-U", "finance", "-d", db, data=sql.encode())


def dump(db):
    content = compose("exec", "-T", "postgres", "pg_dump", "-s", "-O", "-x", "-n", "public",
                      "-T", "public.alembic_version", "-U", "finance", db)
    return "\n".join(line for line in content.splitlines()
                     if not line.startswith(("\\restrict ", "\\unrestrict ")))


def http(method, path, body=None, headers=None, raw=False):
    request = Request("http://127.0.0.1:" + str(args.port) + path, method=method,
                      data=body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode())
    request.add_header("Accept", "application/json")
    if body is not None and not isinstance(body, bytes):
        request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urlopen(request, timeout=20) as response:
            payload = response.read()
            return response.status, payload if raw else (json.loads(payload) if payload else None), response.headers
    except HTTPError as error:
        payload = error.read()
        try:
            parsed = json.loads(payload) if payload else None
        except json.JSONDecodeError:
            parsed = {"error": {"code": "internal_error", "message": payload[:200].decode("utf-8", "replace")}}
        return error.code, parsed, error.headers


def wait_ready():
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            code, body, _ = http("GET", "/readyz")
            if body and all(body.get("checks", {}).get(k) == "ok" for k in ("postgres", "redis", "minio")):
                assert http("GET", "/healthz")[1]["status"] == "ok"
                page = urlopen("http://127.0.0.1:" + str(args.port), timeout=8).read().decode()
                assert 'id="root"' in page
                print("readiness", json.dumps(body), flush=True)
                return
        except (URLError, OSError, ValueError, TypeError):
            pass
        time.sleep(2)
    raise RuntimeError("local services did not become ready")


def assert_error(path, method="POST", body=None, expected_code="workspace_root_invalid", status=422, headers=None):
    got, payload, _ = http(method, path, body, headers)
    assert got == status, (path, got, payload)
    assert payload["error"]["code"] == expected_code, payload
    return payload


def alembic(db, source):
    return compose("exec", "-T", "-e", "POSTGRES_DB=" + db, "api", "python", "-c", source, check=False)


def dashed(public, kind):
    raw = public.split("_", 1)[1]
    return f"{raw[0:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"


def upload(workspace_id, filename, payload, path=None):
    boundary = "----fma"
    extra = ""
    if path:
        extra = f"--{boundary}\r\nContent-Disposition: form-data; name=\"path\"\r\n\r\n{path}\r\n"
    form = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"workspace_id\"\r\n\r\n{workspace_id}\r\n"
        + extra
        + f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
        "Content-Type: text/markdown\r\n\r\n"
    ).encode() + payload + f"\r\n--{boundary}--\r\n".encode()
    return http("POST", "/api/v1/files", form, {"Content-Type": f"multipart/form-data; boundary={boundary}"})


def page_all(limit):
    items, cursor, pages = [], None, 0
    while True:
        path = "/api/v1/workspaces?status=active&limit=" + str(limit)
        if cursor:
            path += "&cursor=" + quote(cursor, safe="")
        code, body, _ = http("GET", path)
        assert code == 200, body
        ids = [item["id"] for item in body["items"]]
        assert len(ids) == len(set(ids))
        overlap = set(ids) & {item["id"] for item in items}
        assert not overlap, overlap
        items.extend(body["items"])
        pages += 1
        cursor = body["next_cursor"]
        if cursor is None:
            return items, pages
        assert ids, "empty page with a continuation cursor"


if not args.already_started:
    for kind in ["container", "volume", "network"]:
        if run(["docker", kind, "ls", *(["-a"] if kind == "container" else []), "-q",
                "--filter", "label=com.docker.compose.project=" + args.project]):
            raise SystemExit(f"existing {kind}; choose a fresh project")
    compose("up", "-d", "--build", capture=False)
wait_ready()
_, target = verify_schema(compose, psql, dump)
assert psql("SELECT indexname FROM pg_indexes WHERE indexname='uq_workspaces_name'") == "uq_workspaces_name"
empty_dump = dump("finance")

from_p0 = "from_p0_" + uuid.uuid4().hex[:8]
psql("CREATE DATABASE " + from_p0)
psql(BASELINE_SQL.read_text(encoding="utf-8"), db=from_p0)
stamped = alembic(from_p0, "from alembic.config import Config; from alembic import command; "
                  "cfg=Config('alembic.ini'); command.stamp(cfg, '0001_p0_baseline'); command.upgrade(cfg, 'head')")
assert "Duplicate workspace names" not in stamped, stamped
assert psql("SELECT version_num FROM alembic_version", db=from_p0) == target
assert dump(from_p0) == empty_dump, "upgrade from 0001 differs from empty-database schema"
print("upgrade from 0001 matches empty install", flush=True)

dup_db = "dup_" + uuid.uuid4().hex[:8]
psql("CREATE DATABASE " + dup_db)
psql(BASELINE_SQL.read_text(encoding="utf-8"), db=dup_db)
psql("""
INSERT INTO users (id, email, display_name, password_hash) VALUES
('01900000-0000-7000-8000-0000000000aa', 'dup@example.invalid', 'dup', 'x');
INSERT INTO workspaces (id, name, owner_id) VALUES
('01900000-0000-7000-8000-0000000000b1', '历史重名', '01900000-0000-7000-8000-0000000000aa'),
('01900000-0000-7000-8000-0000000000b2', '历史重名', '01900000-0000-7000-8000-0000000000aa');
""", db=dup_db)
blocked = alembic(dup_db, "from alembic.config import Config; from alembic import command; "
                  "cfg=Config('alembic.ini'); command.stamp(cfg, '0001_p0_baseline'); command.upgrade(cfg, 'head')")
assert "Duplicate workspace names block unique constraint; not renamed: 历史重名 ->" in blocked, blocked
assert "01900000-0000-7000-8000-0000000000b1" in blocked and "01900000-0000-7000-8000-0000000000b2" in blocked
assert psql("SELECT version_num FROM alembic_version", db=dup_db) == "0001_p0_baseline"
assert psql("SELECT count(*) FROM workspaces WHERE name='历史重名'", db=dup_db) == "2"
print("duplicate names listed and migration stopped without rename", flush=True)
assert psql("SELECT email FROM users WHERE display_name='本地用户'") == "local@alphastation.local"

suffix = uuid.uuid4().hex[:8]
for name in ("ok", "old", "new"):
    (writable / f"{name}-{suffix}").mkdir(exist_ok=True)
bind_ok, bind_old, bind_new = f"/mnt/bind/ok-{suffix}", f"/mnt/bind/old-{suffix}", f"/mnt/bind/new-{suffix}"
code, created, _ = http("POST", "/api/v1/workspaces", {"name": "茅台跟踪-" + suffix, "goal": "三季报", "tickers": ["600519.SH"]})
assert code == 201, created
assert created["root_status"] == "unbound" and created["root_path"] is None
ws = created["id"]
content = "# 原件\nhello-stage2".encode()
code, uploaded, _ = upload(ws, "note.md", content)
assert code == 201, uploaded
old_id, old_hash = uploaded["id"], uploaded["sha256"]
assert uploaded["path"] == "memos/note.md"
code, thread, _ = http("POST", "/api/v1/threads", {"workspace_id": ws, "title": "研报讨论"})
assert code == 201, thread
th = thread["id"]
code, again, _ = http("GET", "/api/v1/workspaces/" + ws)
assert code == 200 and again["counts"]["files"] == 1 and again["counts"]["threads"] == 1
code, listed, _ = http("GET", "/api/v1/workspaces/" + ws + "/files")
assert listed["items"][0]["id"] == old_id
code, threads_page, _ = http("GET", "/api/v1/workspaces/" + ws + "/threads")
assert threads_page["items"][0]["id"] == th
code, raw, headers = http("GET", "/api/v1/files/" + old_id + "/content", raw=True)
assert code == 200 and raw == content and headers.get("ETag") == old_hash

code, bound, _ = http("POST", "/api/v1/workspaces", {"name": "绑定目录-" + suffix, "root_path": bind_ok})
assert code == 201 and bound["root_status"] == "bound" and bound["root_path"] == bind_ok, bound
assert_error("/api/v1/workspaces", body={"name": "未挂载-" + suffix, "root_path": "/opt/not-mounted"})
assert_error("/api/v1/workspaces", body={"name": "只读-" + suffix, "root_path": "/mnt/readonly"})
assert_error("/api/v1/workspaces", body={"name": "隔离卷-" + suffix, "root_path": "/workspaces"})
assert_error("/api/v1/workspaces", body={"name": "占用父目录-" + suffix, "root_path": "/mnt/bind"})
got, picker, _ = http("POST", "/api/v1/system/folder-picker", {"initial_path": bind_ok})
assert got == 400 and picker["error"]["code"] == "unsupported_environment", picker
print("root validation: mounted writable accepted; unmounted, readonly and isolation rejected", flush=True)

code, deleted, _ = http("DELETE", "/api/v1/files/" + old_id, headers={"X-Confirm-Delete": "true"})
assert code == 204
code, tree, _ = http("GET", "/api/v1/workspaces/" + ws + "/files")
assert tree["items"] == []
code, audit, _ = http("GET", "/api/v1/audit-logs?action=file.remove&target_id=" + old_id)
assert any(item["action"] == "file.remove" for item in audit["items"]), audit
new_content = "# 新件\nhello-again".encode()
code, uploaded2, _ = upload(ws, "note.md", new_content, path="memos/note.md")
assert code == 201 and uploaded2["id"] != old_id, uploaded2
old_bytes = http("GET", "/api/v1/files/" + old_id + "/content", raw=True)[1]
new_bytes = http("GET", "/api/v1/files/" + uploaded2["id"] + "/content", raw=True)[1]
assert old_bytes == content and new_bytes == new_content
assert hashlib.sha256(old_bytes).hexdigest() == old_hash

other = str(uuid.uuid4())
psql(f"""INSERT INTO users(id,email,display_name,password_hash) VALUES ('{other}','{other}@example.invalid','other','x');
INSERT INTO workspaces(id,name,owner_id) VALUES ('{other}','secret-{suffix}','{other}');
INSERT INTO files(id,workspace_id,path,name,storage_uri,sha256) VALUES ('{other}','{other}','x.txt','x.txt','/tmp/x','{'a'*64}');
""")
code, hidden, _ = http("GET", "/api/v1/files/file_" + other.replace("-", ""))
assert code == 404, hidden
print("file remove, reupload and cross-workspace permission verified", flush=True)

code, archived_named, _ = http("POST", "/api/v1/workspaces", {"name": "归档同名-" + suffix})
assert code == 201, archived_named
assert http("POST", "/api/v1/workspaces/" + archived_named["id"] + "/archive")[0] == 200
assert_error("/api/v1/workspaces", body={"name": "归档同名-" + suffix}, expected_code="conflict", status=409)
code, first, _ = http("POST", "/api/v1/workspaces", {"name": "改名前-" + suffix})
code, second, _ = http("POST", "/api/v1/workspaces", {"name": "改名后-" + suffix})
assert code == 201, second
assert_error("/api/v1/workspaces/" + second["id"], method="PATCH",
             body={"name": "改名前-" + suffix}, expected_code="conflict", status=409,
             headers={"If-Match": str(second["version"])})
race_name = "并发同名-" + suffix
with ThreadPoolExecutor(max_workers=2) as pool:
    raced = list(pool.map(lambda _: http("POST", "/api/v1/workspaces", {"name": race_name}), (1, 2)))
statuses = sorted(item[0] for item in raced)
assert statuses == [201, 409], raced
assert sum(1 for status, body, _ in raced if status == 201) == 1
assert all(body["error"]["code"] == "conflict" for status, body, _ in raced if status == 409)
print("unique name: archived conflict, rename conflict, one of two concurrent creates succeeded", flush=True)

page_rows = []
for index in range(5):
    code, row, _ = http("POST", "/api/v1/workspaces", {"name": f"翻页{index}-{suffix}"})
    assert code == 201, row
    page_rows.append(row)
for row in page_rows[:2]:
    code, pinned, _ = http("PATCH", "/api/v1/workspaces/" + row["id"], {"pinned": True},
                           {"If-Match": str(row["version"])})
    assert code == 200, pinned
stamps = [
    "2026-11-28 12:00:00+08",
    "2026-11-28 11:00:00+08",
    "2026-11-28 10:00:00+08",
    "2026-11-28 10:00:00+08",
    "2026-11-28 09:00:00+08",
]
for row, stamp in zip(page_rows, stamps):
    psql(f"UPDATE workspaces SET last_activity_at = '{stamp}' WHERE id = '{dashed(row['id'], 'ws')}'")
expected, _ = page_all(200)
pins = [index for index, item in enumerate(expected) if item["pinned"]]
unpins = [index for index, item in enumerate(expected) if not item["pinned"]]
assert pins and unpins and max(pins) + 1 == min(unpins), "pinned rows must precede unpinned rows"
seeded = [row["id"] for row in page_rows]
seeded_listed = [item["id"] for item in expected if item["id"] in seeded]
same_activity = sorted(page_rows[2:4], key=lambda row: row["id"], reverse=True)
assert seeded_listed == [page_rows[0]["id"], page_rows[1]["id"], same_activity[0]["id"], same_activity[1]["id"], page_rows[4]["id"]]
for limit in (1, 2):
    paged, pages = page_all(limit)
    assert [item["id"] for item in paged] == [item["id"] for item in expected]
    assert pages >= 3
print("workspace paging walked to the last page without error, skip or duplicate; limits 1 and 2", flush=True)

kept = b"keep-bytes-after-rebind\n"
code, owner, _ = http("POST", "/api/v1/workspaces", {"name": "换根A-" + suffix, "root_path": bind_old})
assert code == 201 and owner["can_change_root"] is True, owner
code, kept_file, _ = upload(owner["id"], "kept.md", kept)
assert code == 201, kept_file
assert http("GET", "/api/v1/workspaces/" + owner["id"])[1]["can_change_root"] is True
code, rebound, _ = http("PUT", "/api/v1/workspaces/" + owner["id"] + "/root", {"root_path": bind_new})
assert code == 200 and rebound["root_path"] == bind_new and rebound["can_change_root"] is True, rebound
code, leftover, _ = http("GET", "/api/v1/files/" + kept_file["id"] + "/content", raw=True)
assert leftover == kept
fresh = b"written-to-new-root\n"
code, fresh_file, _ = upload(owner["id"], "fresh.md", fresh)
assert code == 201, fresh_file
private_memory = psql("SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE "
                      "table_schema='public' AND table_name='workspaces' AND column_name='bound_memory_private')")
private_dir = "/.fma-" + dashed(owner["id"], "ws") if private_memory == "t" else ""
old_blob = f"{bind_old}{private_dir}/memos/.store/{dashed(kept_file['id'], 'file')}"
new_blob = f"{bind_new}{private_dir}/memos/.store/{dashed(fresh_file['id'], 'file')}"
disk_old_hex = compose("exec", "-T", "api", "python", "-c",
                       f"import pathlib; print(pathlib.Path({old_blob!r}).read_bytes().hex())")
disk_new_hex = compose("exec", "-T", "api", "python", "-c",
                       f"import pathlib; print(pathlib.Path({new_blob!r}).read_bytes().hex())")
assert disk_old_hex == kept.hex() and disk_new_hex == fresh.hex(), (disk_old_hex, disk_new_hex)
assert_error("/api/v1/workspaces", body={"name": "换根B-" + suffix, "root_path": bind_old})
code, outsider, _ = http("POST", "/api/v1/workspaces", {"name": "换根B-" + suffix})
assert code == 201, outsider
assert_error("/api/v1/workspaces/" + outsider["id"] + "/root", method="PUT", body={"root_path": bind_old})
code, tree_b, _ = http("GET", "/api/v1/workspaces/" + outsider["id"] + "/files")
assert tree_b["items"] == []
after_hex = compose("exec", "-T", "api", "python", "-c",
                    f"import pathlib; print(pathlib.Path({old_blob!r}).read_bytes().hex())")
assert after_hex == kept.hex()
print("root rebind keeps original bytes; historical dir stays occupied; new uploads go to the new root", flush=True)

code, archived, _ = http("POST", "/api/v1/workspaces/" + ws + "/archive")
assert archived["status"] == "archived"
code, restored, _ = http("POST", "/api/v1/workspaces/" + ws + "/restore")
assert restored["status"] == "active" and restored["counts"]["threads"] == 1
assert http("GET", "/api/v1/threads/" + th)[1]["id"] == th
print("archive and restore keep files and threads", flush=True)

doomed_name = "待删除-" + suffix
code, doomed, _ = http("POST", "/api/v1/workspaces", {"name": doomed_name})
assert code == 201, doomed
assert http("DELETE", "/api/v1/workspaces/" + doomed["id"])[0] == 409
assert http("POST", "/api/v1/workspaces/" + doomed["id"] + "/archive")[0] == 200
code, gone, _ = http("DELETE", "/api/v1/workspaces/" + doomed["id"])
if psql("SELECT to_regclass('public.storage_reclamations') IS NOT NULL") == "t":
    assert code == 202 and gone == {"workspace_id": doomed["id"], "storage_cleanup": "queued"}, gone
else:
    assert code == 204, gone
assert http("GET", "/api/v1/workspaces/" + doomed["id"])[0] == 404
code, reused, _ = http("POST", "/api/v1/workspaces", {"name": doomed_name})
assert code == 201, reused
print("archived workspace delete clears the row and frees the name", flush=True)


def simultaneous(left, right):
    start = Barrier(2)

    def call(operation):
        start.wait(timeout=10)
        return operation()

    with ThreadPoolExecutor(2) as pool:
        return list(pool.map(call, (left, right)))


for path, field in [(f"/api/v1/workspaces/{ws}", "goal"), (f"/api/v1/threads/{th}", "title")]:
    for attempt in range(3):
        version = http("GET", path)[1]["version"]

        def edit(value):
            return http("PATCH", path, {field: value}, {"If-Match": str(version)})

        values = [f"editor-A-{attempt}", f"editor-B-{attempt}"]
        results = simultaneous(lambda: edit(values[0]), lambda: edit(values[1]))
        statuses = [result[0] for result in results]
        assert sorted(statuses) == [200, 409], (path, statuses)
        rejected = results[statuses.index(409)][1]["error"]
        assert rejected["code"] == "stale_version" and rejected["details"]["current_version"] == version + 1
        stored = http("GET", path)[1]
        assert stored[field] == values[statuses.index(200)] and stored["version"] == version + 1
print("workspace and thread edits: exactly one commit per shared version", flush=True)

for layout, operation in [("same", "create"), ("nested", "rebind"), ("nested", "mixed")]:
    folder = f"claim-{layout}-{operation}-{suffix}"
    (writable / folder / "child").mkdir(parents=True)
    parent = "/mnt/bind/" + folder
    requests = []
    for index, root in enumerate([parent, parent if layout == "same" else parent + "/child"]):
        name = f"{folder}-{index}"
        body = {"root_path": root}
        if operation == "create" or (operation == "mixed" and index == 0):
            requests.append(("POST", "/api/v1/workspaces", {**body, "name": name}))
        else:
            code, row, _ = http("POST", "/api/v1/workspaces", {"name": name})
            assert code == 201
            requests.append(("PUT", f"/api/v1/workspaces/{row['id']}/root", body))
    results = simultaneous(lambda: http(*requests[0]), lambda: http(*requests[1]))
    assert sum(status in (200, 201) for status, _, _ in results) == 1, (layout, operation, results)
    errors = [result["error"] for status, result, _ in results if status == 422]
    assert len(errors) == 1 and errors[0]["code"] == "workspace_root_invalid"
    assert errors[0]["details"]["reason"] == "breaks_isolation"
print("same and nested root claims serialized across creates and rebinds", flush=True)
print("stage2 api checks passed; web=" + "http://127.0.0.1:" + str(args.port), flush=True)
