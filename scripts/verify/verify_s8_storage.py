"""Synthetic cross-store release evidence. Invoked inside the isolated Compose API."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from sqlalchemy import select

from finance_multiagent.infrastructure.persistence.models.models import File
from finance_multiagent.infrastructure.persistence.models.models import Workspace
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.infrastructure.storage.objects import bucket_name
from finance_multiagent.infrastructure.storage.objects import object_store
from finance_multiagent.infrastructure.cache.redis import redis_client
from finance_multiagent.shared.clock import now

API = "http://web"
QDRANT = "http://qdrant:6333/collections/s8_rehearsal"


def request(url, body=None, *, method=None, expect=200):
    headers = {"Content-Type": "application/json"}
    req = Request(url, data=json.dumps(body).encode() if body is not None else None,
                  headers=headers, method=method)
    try:
        with urlopen(req, timeout=5) as response:
            assert response.status == expect, f"{url}: {response.status}"
            data = response.read()
            return json.loads(data) if response.headers.get_content_type() == "application/json" else data
    except HTTPError as exc:
        raise AssertionError(f"{url}: expected {expect}, received {exc.code}: {exc.read()!r}") from exc


def fingerprint(data):
    return sha256(data).hexdigest()


def fixture(marker):
    return f"s8-{marker},2026-12-03,42\n".encode()


def bound_file(marker):
    return Path("/mnt/bind") / f"{marker}.csv"


def managed_file(marker):
    return Path("/workspaces") / f"s8-{marker}.csv"


def point(marker):
    return 1 if marker == "original" else 2


def seed(marker):
    data = fixture(marker)
    checksum = fingerprint(data)
    workspace = request(f"{API}/api/v1/workspaces", {"name": f"S8 {marker}"}, expect=201)
    for path in (managed_file(marker), bound_file(marker)):
        path.write_bytes(data)
    with session_factory().begin() as session:
        for directory, path in (("upload", managed_file(marker)), ("bind", bound_file(marker))):
            session.add(File(id=new_uuid(), workspace_id=decode_id("ws", workspace["id"]),
                             path=f"/{directory}/{path.name}", name=path.name,
                             size_bytes=len(data), storage_uri=str(path), sha256=checksum,
                             origin="upload", created_at=now()))
    storage = object_store()
    for payload in (b"superseded," + data, data):
        storage.put_object(bucket_name(), f"s8/{marker}.csv", BytesIO(payload), len(payload))
    with redis_client() as redis:
        redis.set(f"s8:{marker}", data)
    if marker == "original":
        request(QDRANT, {"vectors": {"size": 2, "distance": "Cosine"}}, method="PUT")
    request(f"{QDRANT}/points?wait=true", {"points": [
        {"id": point(marker), "vector": [1, 0] if marker == "original" else [0, 1],
         "payload": {"sha256": checksum}}
    ]}, method="PUT")
    return {"workspace": workspace["id"]}


def verify(marker, present):
    data = fixture(marker)
    digest = fingerprint(data)
    with session_factory()() as session:
        workspace = session.scalar(select(Workspace).where(Workspace.name == f"S8 {marker}"))
        assert bool(workspace) == present
        if workspace:
            entries = session.scalars(select(File).where(File.workspace_id == workspace.id)).all()
            assert len(entries) == 2
            assert all(entry.sha256 == digest and Path(entry.storage_uri).read_bytes() == data for entry in entries)
    index = request(f"{API}/")
    assert b"/assets/" in index
    assert request(f"{API}/healthz")["status"] == "ok"
    items = request(f"{API}/api/v1/workspaces")["items"]
    assert any(item["name"] == f"S8 {marker}" for item in items) == present
    assert managed_file(marker).is_file() == bound_file(marker).is_file() == present
    with redis_client() as redis:
        assert redis.get(f"s8:{marker}") == (data if present else None)
    storage = object_store()
    key = f"s8/{marker}.csv"
    versions = list(storage.list_objects(bucket_name(), prefix=key, include_version=True))
    assert len(versions) == (2 if present else 0)
    if present:
        recovered = set()
        for version in versions:
            response = storage.get_object(bucket_name(), key, version_id=version.version_id)
            try:
                recovered.add(response.read())
            finally:
                response.close()
                response.release_conn()
        assert recovered == {data, b"superseded," + data}
    result = request(f"{QDRANT}/points", {
        "ids": [point(marker)], "with_payload": True, "with_vector": True,
    })["result"]
    assert len(result) == int(present)
    if present:
        assert result[0]["payload"]["sha256"] == digest
        assert result[0]["vector"] == ([1.0, 0.0] if marker == "original" else [0.0, 1.0])
    return {"marker": marker, "present": present, "payload_sha256": digest, "minio_versions": len(versions)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("seed", "present", "absent"))
    parser.add_argument("marker", choices=("original", "candidate"))
    args = parser.parse_args()
    result = seed(args.marker) if args.action == "seed" else verify(args.marker, args.action == "present")
    print(json.dumps(result))


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
