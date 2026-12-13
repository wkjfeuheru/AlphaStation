"""Build and start the persistent, loopback-only frontend test stack."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "fma-ui-test"


def stop_legacy_workers():
    ids = subprocess.check_output([
        "docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={PROJECT}",
        "--filter", "label=com.docker.compose.service=job-worker",
    ], text=True).split()
    for ident in ids:
        running = subprocess.check_output(["docker", "inspect", "-f", "{{.State.Running}}", ident], text=True)
        if running.strip() != "true":
            continue
        deadline = time.monotonic() + 180
        while True:
            inventory = subprocess.check_output([
                "docker", "exec", "-e", "FMA_RELEASE_CONTROL=1", ident, "python", "-m",
                "finance_multiagent.application.operations.release", "inspect",
            ])
            blockers = json.loads(inventory)["blockers"]
            if not blockers:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Legacy worker still has pending work: {', '.join(blockers)}")
            time.sleep(2)
    if ids:
        subprocess.run(["docker", "stop", "-t", "45", *ids], check=True)
    return ids


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8181)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    subprocess.run([sys.executable, ROOT / "scripts/ops/configure.py"], check=True)
    env = dict(os.environ, FMA_WEB_PORT=str(args.port),
               FMA_BIND_WRITABLE="./var/ui-test/writable",
               FMA_SESSION_LOG_HOST_DIR="./var/ui-test/session-logs",
               FMA_BIND_READONLY="./var/ui-test/readonly")
    command = ["docker", "compose", "-f", "docker-compose.yml", "-p", PROJECT]

    def compose(*args, capture=False):
        return subprocess.run([*command, *args], cwd=ROOT, env=env, check=True,
                              stdout=subprocess.PIPE if capture else None)

    config = json.loads(compose("config", "--format", "json", capture=True).stdout)
    settings = config["services"]["api"]["environment"]
    if settings["FMA_S4_SANDBOX"] == "1":
        compose("--profile", "s4-images", "build", "sandbox-js-image",
                "sandbox-python-image", "sandbox-bash-image")
    if settings["FMA_S5_SEMANTIC_MEMORY"] == "1":
        command.extend(["--profile", "s5-memory"])
    if urlsplit(settings["FMA_IWENCAI_MCP_URL"] or "").hostname == "iwencai-mcp":
        command.extend(["--profile", "iwencai"])

    compose("build")
    legacy = stop_legacy_workers()
    compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "180")
    base = f"http://127.0.0.1:{args.port}"
    with urlopen(base, timeout=10) as response:
        html = response.read().decode()
    script = re.search(r'<script\b[^>]*\bsrc="(/assets/[^"]+\.js)"', html)
    if 'id="root"' not in html or not script:
        raise RuntimeError("Workbench HTML or built JavaScript entry missing")
    with urlopen(base + script[1], timeout=10) as response:
        if "javascript" not in response.headers.get_content_type():
            raise RuntimeError("Workbench JavaScript asset unavailable")
    with urlopen(base + "/healthz", timeout=10) as response:
        json.load(response)
    if settings["FMA_AUTH_MODE"] == "local":
        with urlopen(base + "/api/v1/workspaces", timeout=10) as response:
            if not isinstance(json.load(response)["items"], list):
                raise RuntimeError("Unexpected workspace list response")
    if legacy:
        subprocess.run(["docker", "rm", *legacy], check=True)
    print(f"Workbench ready: {base}")


if __name__ == "__main__":
    main()
