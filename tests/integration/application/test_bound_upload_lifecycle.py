"""Bound storage acceptance, using a disposable host directory shared by API and worker."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import asyncio
import os

import httpx
import pytest
from pypdf import PdfWriter
from sqlalchemy import text

from finance_multiagent.infrastructure.persistence.models.knowledge import CleanupJob
from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.application.workspaces import knowledge_cleanup
from finance_multiagent.application.workspaces import tool_files as workspace_files
from finance_multiagent.infrastructure.filesystem.workspace import HostFS


async def upload_fixture(bound, *, api_url=None):
    from finance_multiagent.composition.bootstrap import seed_local_user
    from finance_multiagent.composition.web import app

    seed_local_user()
    writer, pdf = PdfWriter(), BytesIO()
    writer.add_blank_page(width=72, height=72)
    writer.write(pdf)
    transport = None if api_url else httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=api_url or "http://test/api/v1/") as client:
        async def call(method, url, **kwargs):
            response = await client.request(method, url, **kwargs)
            response.raise_for_status()
            return response.json() if response.content else None

        ws = await call("POST", "workspaces", json={"root_path":str(bound), "name":str(uuid4())})
        async def upload(name, payload, mime):
            return await call("POST", "files", data={"workspace_id":ws["id"]}, files={"file":(name,payload,mime)})
        retained = await upload("source.pdf", pdf.getvalue(), "application/pdf")
        await call("DELETE", "files/" + retained["id"], headers={"X-Confirm-Delete":"true"})
        cleared = await upload("copy.txt", b"original", "text/plain")
        asset = await call("POST", f"workspaces/{ws['id']}/knowledge-assets",
                           json={"file_id":cleared["id"],"sha256":cleared["sha256"]})
        base = "knowledge-assets/" + asset["id"]
        await call("POST", base + "/archive")
        impact = await call("GET", base + "/deletion-impact")
        job = await call("POST", base + "/deletion-jobs", json={"confirmed":True,"snapshot":impact["snapshot"]})
        return {"workspace":ws["id"], "retained":retained["id"], "cleared":cleared["id"], "job":job["id"]}


def verify_worker_and_snapshot(factory, fixture, tmp_path):
    import release_backup
    import volume_snapshot

    with factory() as session:
        retained = session.get(File, decode_id("file", fixture["retained"]))
        parsed = workspace_files.parse_pdf(session, retained.workspace_id, fixture["retained"], retained.sha256)
        assert parsed["sha256"] == retained.sha256 and parsed["name"] == "source.pdf"
        assert retained.removed_at and Path(retained.storage_uri).is_file()
        assert ".fma-" + str(retained.workspace_id) in Path(retained.storage_uri).parts
    for _ in range(2):
        assert knowledge_cleanup.process_one()
    with factory() as session:
        job = session.get(CleanupJob, decode_id("del", fixture["job"]))
        assert job.state == "succeeded" and job.progress["objects"]["upload"] == "removed", job.error
        cleared = session.get(File, decode_id("file", fixture["cleared"]))
        retained = session.get(File, decode_id("file", fixture["retained"]))
        assert not Path(cleared.storage_uri).exists()
        def inventory():
            return {uri:(sha, removed) for uri,sha,removed in session.scalar(text(release_backup.BOUND_INVENTORY_SQL))}
        items = inventory()
        assert items[retained.storage_uri] == (retained.sha256, False)
        assert items[cleared.storage_uri] == (cleared.sha256, True)
        job.progress = {**job.progress, "sha256":"0"*64}
        session.flush()
        assert inventory()[cleared.storage_uri] == (cleared.sha256, False)
        records = [(release_backup.attachment_key(uri), *items[uri]) for uri in (retained.storage_uri, cleared.storage_uri)]
        archive, blobs = tmp_path / "archive.json", tmp_path / "blobs"
        assert volume_snapshot.copy_bound(Path("/mnt/bind"), archive, blobs, records) == 1
        dest = tmp_path / "restored"
        dest.mkdir()
        volume_snapshot.restore_bound(dest, archive, blobs)
        assert (dest / records[0][0]).read_bytes() == Path(retained.storage_uri).read_bytes()
        assert not (dest / records[1][0]).exists()


@pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1" or "/mnt/bind" not in HostFS().mount_points(),
                    reason="requires the isolated database and a disposable bind mount")
def test_bound_upload_lifecycle(factory, tmp_path, monkeypatch):
    monkeypatch.setenv("FMA_AUTH_MODE", "local")
    monkeypatch.setenv("WORKSPACE_DATA_ROOT", str(tmp_path / "private"))
    monkeypatch.syspath_prepend(str(next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists()) / "scripts" / "ops"))
    with TemporaryDirectory(dir="/mnt/bind") as bound:
        fixture = asyncio.run(upload_fixture(bound))
        verify_worker_and_snapshot(factory, fixture, tmp_path)
