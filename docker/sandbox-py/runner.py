"""Run the submitted calculation and publish its declared output envelope."""
import base64
import json
import os
from pathlib import Path
import socket
import stat
import struct
import subprocess
import sys


def read_file(name, limit):
    fd = os.open("/output/" + name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise ValueError("invalid output file")
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("output too large")
    return data


def run():
    config = json.loads(Path("/input/control.json").read_bytes())
    result = subprocess.run([sys.executable, "-I", "/input/program.py"], check=False)
    if result.returncode:
        raise SystemExit(137 if result.returncode == -9 else 1)

    summary = json.loads(read_file("result.json", 64 * 1024))
    files, remaining = {}, 6 * 1024 * 1024
    for name in config["outputs"]:
        try:
            data = read_file(name, remaining)
        except FileNotFoundError:
            continue
        remaining -= len(data)
        files[name] = base64.b64encode(data).decode("ascii")
    payload = json.dumps({"type":"result", "stage_id":config["id"], "result":summary, "files":files}).encode()
    with socket.socket(socket.AF_UNIX) as stream:
        stream.connect("/channel/runner.sock")
        stream.sendall(struct.pack(">I", len(payload)) + payload)


if __name__ == "__main__":
    run()
