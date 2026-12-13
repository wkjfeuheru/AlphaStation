"""Standalone real-Broker/Docker acceptance probe, run in an isolated Linux harness.

Mount a dedicated volume at /isolated and the Docker socket; set SANDBOX_PROJECT,
FMA_S4_VOLUME, FMA_S4_BASH_IMAGE, and FMA_S4_SANDBOX=1. No production volumes are used.
"""
import asyncio
import base64
import json
import time
from uuid import uuid4

from finance_multiagent.infrastructure.filesystem.archive import pack
from finance_multiagent.infrastructure.filesystem.archive import unpack
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.infrastructure.sandbox import isolated as broker


async def execute(command, files=None, *, timeout=10, expect_failure=False):
    identity = uuid4()
    async with broker.client() as docker:
        image = await broker.image_id(docker, "bash")
    spec = broker.Start(language="bash", image=image, fingerprint="sha256:" + identity.hex * 2,
        deadline=time.time() + timeout + 3, code=command, inputs={"cwd": ".", "timeout": timeout},
        materials={}, files={"workspace.tar": base64.b64encode(pack(files or {})).decode()},
        outputs=["workspace.tar"], contracts={})
    try:
        await broker.start(identity, spec)
        async with broker.client() as docker:
            config = (await docker.get(f"/containers/{broker.container(identity)}/json")).json()
        assert config["HostConfig"]["NetworkMode"] == "none"
        assert config["HostConfig"]["ReadonlyRootfs"] is True
        assert config["Config"]["User"] == "10001:10001"
        deadline = time.monotonic() + timeout + 10
        while time.monotonic() < deadline:
            state = await broker.inspect(identity)
            if state["status"] == "exited":
                break
            await asyncio.sleep(.1)
        else:
            raise AssertionError("sandbox did not terminate")
        if expect_failure:
            assert state["error"], state
            return None, None
        assert state["error"] is None, state
        exported = (broker.directory(identity) / "export/workspace.tar").read_bytes()
        return state["result"], unpack(exported)
    finally:
        await broker.stop(identity)
        await broker.release(identity)


async def main():
    checks = []
    result, files = await execute("export TEST_STATE=kept; mkdir -p research; python -c \"print(100+5)\"; "
                                  "node -e \"require('fs').writeFileSync('research/result.txt','105')\"")
    assert result["exit_code"] == 0 and result["stdout"] == "105\n"
    assert files["research/result.txt"] == b"105"
    checks.append("shell_python_node")
    result, files = await execute('printf "%s" "${TEST_STATE-unset}"; cat research/result.txt', files)
    assert result["stdout"] == "unset105"
    checks.append("files_persist_shell_state_does_not")
    result, _ = await execute("printf failure >&2; exit 7")
    assert result["exit_code"] == 7 and result["stderr"] == "failure"
    checks.append("nonzero_exit_is_reported")
    result, _ = await execute("python -c \"print('x'*40000)\"")
    assert result["stdout_truncated"] and len(result["stdout"]) == 32000
    checks.append("bounded_output")
    result, _ = await execute("sleep 10", timeout=1)
    assert result["timed_out"] and result["exit_code"] != 0
    checks.append("timeout_terminates_processes")
    result, _ = await execute("sleep 60 & echo completed")
    assert result["stdout"] == "completed\n"
    checks.append("background_processes_are_removed")
    result, _ = await execute("test ! -S /var/run/docker.sock && "
        "! touch /etc/core-probe && ! touch /input/core-probe && "
        "python -c \"import socket; s=socket.socket(); s.settimeout(1); "
        "print(s.connect_ex(('203.0.113.1',80)) != 0)\"")
    assert result["exit_code"] == 0 and result["stdout"] == "True\n"
    checks.append("offline_readonly_host_boundary")
    await execute("ln -s /etc/passwd escape", expect_failure=True)
    checks.append("unsafe_output_rejected")
    from tempfile import TemporaryDirectory
    from pathlib import Path
    from finance_multiagent.infrastructure.filesystem.files import ProjectFiles
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        fs = ProjectFiles(root / "root")
        original = fs.write("folder/a", "original")
        outside = root / "outside"
        outside.mkdir()
        (outside / "a").write_text("secret")
        original_path = fs.path
        def swap(value):
            path = original_path(value)
            (fs.root / "folder").rename(fs.root / "moved")
            (fs.root / "folder").symlink_to(outside, target_is_directory=True)
            return path
        fs.path = swap
        try:
            fs.write("folder/a", "bad", original["sha256"])
        except (OSError, DomainError):
            assert (outside / "a").read_text() == "secret"
        else:
            raise AssertionError("parent swap was accepted")
    checks.append("linux_parent_swap_rejected")
    print(json.dumps({"passed": len(checks), "checks": checks}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
