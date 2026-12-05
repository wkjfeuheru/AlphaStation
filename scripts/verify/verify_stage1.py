"""Exercise a disposable acceptance Compose project; leave it running for review."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.error import URLError
from urllib.request import urlopen
import uuid

from stage_schema import verify_schema

ROOT = Path(__file__).resolve().parents[2]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--project", required=True, help="dedicated project starting with fma-stage1-")
parser.add_argument("--port", required=True, type=int)
parser.add_argument("--already-started", action="store_true", help="verify an explicitly pre-started acceptance stack")
args = parser.parse_args()
if not re.fullmatch(r"fma-stage1-[a-z0-9-]+", args.project):
    parser.error("use a dedicated fma-stage1-* project")
env = {**os.environ, "FMA_WEB_PORT": str(args.port)}
prefix = ["docker", "compose", "-p", args.project]


def run(command, data=None, capture=True):
    result = subprocess.run(command, input=data, cwd=ROOT, env=env, check=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout.decode("utf-8").strip() if capture else ""


def compose(*command, data=None, capture=True):
    return run(prefix + list(command), data=data, capture=capture)


def psql(sql, db="finance"):
    return compose("exec", "-T", "postgres", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
                   "-U", "finance", "-d", db, data=sql.encode())


def dump(db):
    content = compose("exec", "-T", "postgres", "pg_dump", "-s", "-O", "-x", "-n", "public",
                      "-T", "public.alembic_version", "-U", "finance", db)
    return "\n".join(line for line in content.splitlines()
                     if not line.startswith(("\\restrict ", "\\unrestrict ")))


def wait_ready():
    base = f"http://127.0.0.1:{args.port}"
    deadline = time.monotonic() + 95
    while time.monotonic() < deadline:
        try:
            with urlopen(base + "/readyz", timeout=7) as response:
                body = json.load(response)
            if all(body["checks"].get(k) == "ok" for k in ("postgres", "redis", "minio")):
                with urlopen(base + "/healthz", timeout=4) as response:
                    assert json.load(response)["status"] == "ok"
                with urlopen(base, timeout=4) as response:
                    assert 'id="root"' in response.read().decode()
                print("readiness", json.dumps(body), flush=True)
                return
        except (URLError, OSError, ValueError):
            pass
        time.sleep(2)
    raise RuntimeError("local services did not become ready")


if not args.already_started:
    for kind in ["container", "volume", "network"]:
        if run(["docker", kind, "ls", *(["-a"] if kind == "container" else []), "-q",
                "--filter", "label=com.docker.compose.project=" + args.project]):
            raise SystemExit(f"existing {kind}; choose a fresh project")
    compose("up", "-d", "--build", capture=False)
wait_ready()
reference, target = verify_schema(compose, psql, dump)
marker = str(uuid.uuid4())

sandbox_id = compose("ps", "-aq", "sandbox-check")
sandbox = json.loads(run(["docker", "inspect", sandbox_id]))[0]
limits = sandbox["HostConfig"]
assert sandbox["State"]["ExitCode"] == 0 and sandbox["Config"]["User"] == "10001:10001"
assert limits["NetworkMode"] == "none" and limits["ReadonlyRootfs"] and limits["Memory"] > 0
assert limits["NanoCpus"] > 0 and limits["PidsLimit"] > 0 and "ALL" in limits["CapDrop"]

psql(f"INSERT INTO users(id,email,display_name,password_hash) VALUES ('{marker}','{marker}@example.invalid','stage1','disabled')")
file_and_object = """
import hashlib, io, sys
from pathlib import Path
from finance_multiagent.core.infra import object_store, bucket_name
marker, action = sys.argv[1:]
payload = marker.encode()
path = Path('/workspaces') / ('stage1-' + marker)
store, bucket, key = object_store(), bucket_name(), 'stage1/' + marker
if action == 'write':
    path.write_bytes(payload)
    store.put_object(bucket, key, io.BytesIO(payload), len(payload))
assert store.get_bucket_versioning(bucket).status == 'Enabled'
with store.get_object(bucket, key) as response:
    assert response.read() == path.read_bytes() == payload
print(hashlib.sha256(payload).hexdigest())
"""
expected = hashlib.sha256(marker.encode()).hexdigest()


def check_witness(action):
    assert psql(f"SELECT count(*) FROM users WHERE id='{marker}' AND display_name='stage1'") == "1"
    assert compose("exec", "-T", "api", "python", "-", marker, action, data=file_and_object.encode()) == expected


check_witness("write")
compose("restart", "postgres", "redis", "minio", "job-worker", "api", "web", capture=False)
wait_ready()
check_witness("read")
print("restart: database, versioned object and workspace file verified", flush=True)
compose("up", "-d", "--force-recreate", "--wait", capture=False)
wait_ready()
check_witness("read")
assert psql("SELECT version_num FROM alembic_version") == target
assert dump(reference) == dump("finance")
print("recreate: schema and witnesses verified; id=" + marker + " sha256=" + expected, flush=True)
