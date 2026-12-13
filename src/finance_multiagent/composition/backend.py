"""Supervise the API and queue consumer as separate application processes."""
import signal
import subprocess
import sys
import time
from pathlib import Path
from threading import Event


def main():
    stopping = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopping.set())
    Path("/tmp/worker-ready").unlink(missing_ok=True)
    children = []
    try:
        for args in (["api", "finance_multiagent.composition.web:app", "--host",
                      "0.0.0.0", "--port", "8000"], ["worker"]):
            child = subprocess.Popen([sys.executable, "-m", "finance_multiagent.composition.logging", *args])
            children.append(child)
        while not stopping.wait(0.2):
            for child in children:
                if child.poll() is not None:
                    print(f"{child.args[3]} exited unexpectedly ({child.returncode})", file=sys.stderr, flush=True)
                    return 1
        return 0
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        deadline = time.monotonic() + 30
        for child in children:
            try:
                child.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    sys.exit(main())
