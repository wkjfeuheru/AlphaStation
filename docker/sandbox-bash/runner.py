"""Run one shell, bound its output, and return a file-only workspace snapshot."""
import base64
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

sys.path.insert(0, "/opt/fma")
from finance_multiagent.infrastructure.filesystem.files import ProjectFiles, atomic_write
from finance_multiagent.infrastructure.filesystem.archive import pack, unpack


def drain(stream, output):
    total = 0
    kept = bytearray()
    while chunk := stream.read(8192):
        total += len(chunk)
        kept.extend(chunk[:max(0, 32000 - len(kept))])
    output.update(text=kept.decode("utf-8", errors="replace"), truncated=total > len(kept))


def main():
    control = json.loads(Path("/input/control.json").read_text())
    inputs = json.loads(Path("/input/inputs.json").read_text())
    # Reserve the sole result connection before any untrusted command runs.
    channel = socket.socket(socket.AF_UNIX)
    channel.connect("/channel/runner.sock")
    fs = ProjectFiles("/output/workspace")
    for name, data in unpack(Path("/input/workspace.tar").read_bytes()).items():
        atomic_write(fs.path(name), data)
    cwd = fs.root if inputs["cwd"] == "." else fs.path(inputs["cwd"])
    stdout, stderr = {}, {}
    process = subprocess.Popen(["/bin/bash", "--noprofile", "--norc", "/input/program.sh"], cwd=cwd,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               start_new_session=True, env={"PATH": "/usr/local/bin:/usr/bin:/bin",
                               "HOME": "/tmp", "LANG": "C.UTF-8", "MPLCONFIGDIR": "/tmp/matplotlib",
                               "FM_SKILLS_DIR": "/opt/fma/skills", "RC_OUTPUT_DIR": str(fs.root),
                               "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"})
    readers = [threading.Thread(target=drain, args=(process.stdout, stdout), daemon=True),
               threading.Thread(target=drain, args=(process.stderr, stderr), daemon=True)]
    for reader in readers:
        reader.start()
    timed_out = False
    try:
        process.wait(timeout=inputs["timeout"])
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
    # Kill detached children too before inspecting files. The container has its own
    # PID namespace; the runner is the only process of this uid that must survive.
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and int(entry.name) not in (1, os.getpid()):
            try:
                os.kill(int(entry.name), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    for reader in readers:
        reader.join(timeout=2)
    if any(reader.is_alive() for reader in readers):
        raise RuntimeError("detached process retained output pipes")
    deadline = time.monotonic() + 2
    while True:
        live = []
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit() and int(entry.name) not in (1, os.getpid()):
                try:
                    state = (entry / "stat").read_text().rsplit(") ", 1)[1].split()[0]
                    if state != "Z":
                        live.append(entry.name)
                except FileNotFoundError:
                    pass
        if not live:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("child termination unconfirmed")
        time.sleep(.01)
    result = {"summary": "Shell timed out" if timed_out else f"Shell exited with code {process.returncode}",
              "exit_code": process.returncode, "stdout": stdout["text"], "stderr": stderr["text"],
              "stdout_truncated": stdout["truncated"], "stderr_truncated": stderr["truncated"], "timed_out": timed_out}
    packet = {"type": "result", "stage_id": control["id"], "result": result,
              "files": {"workspace.tar": base64.b64encode(pack(fs.snapshot())).decode()}}
    payload = json.dumps(packet, ensure_ascii=False).encode()
    channel.sendall(struct.pack(">I", len(payload)) + payload)
    channel.close()


if __name__ == "__main__":
    main()
