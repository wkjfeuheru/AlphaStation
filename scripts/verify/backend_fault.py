"""Fault injection for explicitly isolated Compose acceptance projects."""
import subprocess
import time


def kill_child(project, container, role):
    if not project.startswith(("fma-stage3-", "fma-p1-")) or role not in ("api", "worker"):
        raise ValueError("Expected an isolated acceptance project and a backend role")
    labels = subprocess.check_output(["docker", "inspect", "-f",
        '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}',
        container], text=True).strip()
    if labels != f"{project} api":
        raise ValueError("Container does not belong to the requested test backend")
    script = """
import os, signal, sys
from pathlib import Path
matches = []
for path in Path('/proc').glob('[0-9]*/cmdline'):
    try:
        args = path.read_bytes().split(b'\\0')
    except FileNotFoundError:
        continue
    if args[1:4] == [b'-m', b'finance_multiagent.composition.logging', sys.argv[1].encode()]:
        matches.append(int(path.parent.name))
assert len(matches) == 1, matches
os.kill(matches[0], signal.SIGKILL)
"""
    subprocess.run(["docker", "exec", container, "python", "-c", script, role], check=True)


def restarts(container):
    return int(subprocess.check_output(["docker", "inspect", "-f", "{{.RestartCount}}", container]))


def wait_restarted(container, previous):
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline:
        if restarts(container) > previous:
            health = subprocess.check_output(["docker", "inspect", "-f", "{{.State.Health.Status}}", container])
            if health.strip() == b"healthy":
                return
        time.sleep(.5)
    raise RuntimeError("Backend did not restart and become healthy")
