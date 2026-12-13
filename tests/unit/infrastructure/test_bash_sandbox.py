import io
import tarfile

import pytest
from pydantic import ValidationError

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.harness.tools import workspace as sandbox_contract
from finance_multiagent.infrastructure.sandbox.wire import policy


def test_bash_accepts_shell_command_without_python_result_contract():
    assert hasattr(sandbox_contract, "BashProgram"), "Bash execution contract is missing"
    program = sandbox_contract.BashProgram(command="python script.py", cwd="research", timeout=30)
    assert program.command == "python script.py"
    with pytest.raises(ValidationError):
        sandbox_contract.BashProgram(command="pwd", cwd="../other")
    with pytest.raises(ValidationError):
        sandbox_contract.BashProgram(command="pwd", timeout=301)
    assert policy("bash").seconds == 300


def test_workspace_archive_roundtrip_and_link_rejection():
    from finance_multiagent.infrastructure.filesystem import archive as workspace_archive
    assert hasattr(workspace_archive, "pack"), "workspace transfer is missing"
    files = {"研究/a.txt": b"hello", "empty.bin": b""}
    assert workspace_archive.unpack(workspace_archive.pack(files)) == files
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        item = tarfile.TarInfo("escape")
        item.type, item.linkname = tarfile.SYMTYPE, "/etc/passwd"
        archive.addfile(item)
    with pytest.raises(DomainError):
        workspace_archive.unpack(stream.getvalue())


def test_broker_captures_nonzero_shell_exit_as_a_completed_execution(tmp_path):
    import base64
    from types import SimpleNamespace
    from finance_multiagent.infrastructure.sandbox.isolated import capture
    (tmp_path / "export").mkdir()
    job = SimpleNamespace(finished_frame=False, calls={}, folder=tmp_path,
                          spec=SimpleNamespace(language="bash", outputs=["workspace.tar"]))
    result = {"summary": "exit 7", "exit_code": 7, "stdout": "", "stderr": "failed",
              "stdout_truncated": False, "stderr_truncated": False, "timed_out": False}
    capture(job, {"type": "result", "stage_id": "test", "result": result,
                  "files": {"workspace.tar": base64.b64encode(b"archive").decode()}})
    assert job.finished_frame


def test_core_bash_calculation_can_be_resolved_by_existing_delivery_contract():
    from types import SimpleNamespace
    from uuid import uuid4
    from finance_multiagent.application.provenance.calculations import get_record
    from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
    ident, plan, run, ws = (uuid4() for _ in range(4))
    metadata = {"language": "bash", "input_refs": [], "output_refs": [{"artifact_id": "art_output"}],
                "environment": "sha256:image", "code_ref": {"content_hash": "sha256:code"}}
    call = SimpleNamespace(id=ident, workspace_id=ws, tool="bash", status="succeeded",
        state={"plan_id": str(plan), "run_id": str(run), "calculation": metadata},
        result={"calculation_ref": "calc_" + str(ident)})
    session = SimpleNamespace(get=lambda model, key: call if model is WorkspaceToolCall else None)
    record = get_record(session, ident)
    assert record.plan_id == plan and record.task_run_id == run
    assert record.metadata_json == metadata
    call.status = "failed"
    assert get_record(session, ident) is None


def test_bash_readiness_does_not_require_retired_python_image(monkeypatch):
    import asyncio
    import httpx
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from finance_multiagent.infrastructure.sandbox import isolated as broker
    async def get(path):
        return SimpleNamespace(raise_for_status=lambda: None)
    @asynccontextmanager
    async def client():
        yield SimpleNamespace(get=get)
    async def image_id(docker, language):
        if language != "bash":
            raise httpx.HTTPError("image absent")
        return "sha256:bash"
    monkeypatch.setattr(broker, "environment", lambda: None)
    monkeypatch.setattr(broker, "client", client)
    monkeypatch.setattr(broker, "image_id", image_id)
    assert asyncio.run(broker.ready())["images"] == {"bash": "sha256:bash"}
