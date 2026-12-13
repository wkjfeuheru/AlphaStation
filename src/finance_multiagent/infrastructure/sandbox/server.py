"""Private Docker broker. The worker can request only a fixed workspace sandbox."""

import base64
import os
import struct
import threading
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(docs_url=None, openapi_url=None)
from finance_multiagent.infrastructure.sandbox.isolated import router as isolated_router

app.include_router(isolated_router)
project = os.environ.get("SANDBOX_PROJECT", "")
guard = threading.Lock()
exec_slots = threading.BoundedSemaphore(2)
from weakref import WeakValueDictionary
workspace_locks = WeakValueDictionary()



class Execution(BaseModel):
    workspace: UUID
    code: str = Field(max_length=65000)
    env: dict[str, str] = {}


def ensure(client, identity):
    name = f"{project}-ws-{identity.hex}"
    labels = {"fma.sandbox.project": project, "fma.sandbox.workspace": identity.hex}
    with guard:
        lookup = client.get(f"/containers/{name}/json")
        if lookup.status_code == 404:
            import json

            owned = client.get(
                "/containers/json",
                params={"all": "1", "filters": json.dumps({"label": [f"fma.sandbox.project={project}"]})},
            )
            owned.raise_for_status()
            if len(owned.json()) >= 8:
                idle = [c for c in owned.json() if c["State"] in {"exited", "created"}]
                if not idle:
                    print('{"event":"ops.alert","metric":"sandbox_capacity","state":"firing"}',flush=True)
                    raise HTTPException(409, "sandbox_capacity")
                client.delete("/containers/" + idle[0]["Id"]).raise_for_status()
            mounts = [{"Type": "volume", "Source": f"{project}-output-{identity.hex}", "Target": "/workspace"}]
            for sub, target in [("data", "/mnt/data"), ("skills", "/mnt/skills"), ("skills", "/mnt/tools")]:
                mounts.append(
                    {
                        "Type": "volume",
                        "Source": project + "_sandbox-inputs",
                        "Target": target,
                        "ReadOnly": True,
                        "VolumeOptions": {"Subpath": identity.hex + "/" + sub},
                    }
                )
            created = client.post(
                "/containers/create",
                params={"name": name},
                json={
                    "Image": project + "-sandbox:p0",
                    "User": "10001:10001",
                    "Cmd": ["sleep", "infinity"],
                    "Labels": labels,
                    "HostConfig": {
                        "NetworkMode": "none",
                        "ReadonlyRootfs": True,
                        "CapDrop": ["ALL"],
                        "SecurityOpt": ["no-new-privileges:true"],
                        "Memory": 268435456,
                        "NanoCpus": 1000000000,
                        "PidsLimit": 64,
                        "Tmpfs": {"/tmp": "rw,nosuid,nodev,size=32m"},
                        "Mounts": mounts,
                    },
                },
            )
            created.raise_for_status()
        else:
            lookup.raise_for_status()
            if lookup.json()["Config"]["Labels"] != {**lookup.json()["Config"]["Labels"], **labels}:
                raise HTTPException(409, "sandbox_identity_mismatch")
            if lookup.json()["State"]["Running"]:
                return name
        started = client.post(f"/containers/{name}/start")
        if started.status_code != 304:
            started.raise_for_status()
    return name


class FileRequest(BaseModel):
    workspace: UUID
    path: str = Field(max_length=180)


@app.post("/file")
def read_output(req: FileRequest):
    from pathlib import PurePosixPath
    import io
    import tarfile
    from fastapi.responses import Response

    path = PurePosixPath(req.path)
    if path.is_absolute() or ".." in path.parts or "\\" in req.path or not path.name:
        raise HTTPException(422, "invalid_path")
    with httpx.Client(
        transport=httpx.HTTPTransport(uds="/var/run/docker.sock"), base_url="http://docker/v1.47", timeout=20
    ) as client:
        name = f"{project}-ws-{req.workspace.hex}"
        lookup = client.get(f"/containers/{name}/json")
        if (
            lookup.status_code != 200
            or lookup.json()["Config"]["Labels"].get("fma.sandbox.workspace") != req.workspace.hex
        ):
            raise HTTPException(404, "unknown_workspace")
        with client.stream(
            "GET", f"/containers/{name}/archive", params={"path": "/workspace/" + path.as_posix()}
        ) as response:
            if response.status_code != 200:
                raise HTTPException(404, "not_found")
            content = bytearray()
            for chunk in response.iter_bytes():
                content.extend(chunk)
                if len(content) > 11 * 1024 * 1024:
                    raise HTTPException(413, "file_too_large")
        with tarfile.open(fileobj=io.BytesIO(content)) as archive:
            members = archive.getmembers()
            if len(members) != 1 or not members[0].isfile() or members[0].size > 10 * 1024 * 1024:
                raise HTTPException(422, "expected_regular_file")
            return Response(archive.extractfile(members[0]).read(), media_type="application/octet-stream")


@app.post("/execute")
def execute(req: Execution):
    with guard:
        workspace_lock = workspace_locks.setdefault(req.workspace,threading.Lock())
    with workspace_lock, exec_slots, httpx.Client(
        transport=httpx.HTTPTransport(uds="/var/run/docker.sock"), base_url="http://docker/v1.47", timeout=135
    ) as client:
        name = ensure(client, req.workspace)
        encoded = base64.b64encode(req.code.encode()).decode()
        env = [f"{key}={value}" for key, value in (req.env or {}).items() if key and value is not None]
        created = client.post(
            "/containers/" + name + "/exec",
            json={
                "AttachStdout": True,
                "AttachStderr": True,
                "Cmd": ["python", "-I", "/opt/execute.py", encoded],
                "User": "10001:10001",
                **({"Env": env} if env else {}),
            },
        )
        created.raise_for_status()
        res = client.post("/exec/" + created.json()["Id"] + "/start", json={"Detach": False, "Tty": False})
        res.raise_for_status()
        buf, data = res.content, bytearray()
        while len(buf) >= 8:
            length = struct.unpack(">I", buf[4:8])[0]
            data.extend(buf[8 : 8 + length])
            buf = buf[8 + length :]
        import json

        return json.loads(data)
