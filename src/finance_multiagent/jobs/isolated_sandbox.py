"""Broker-side Docker lifecycle and isolated runner transport."""
import asyncio
import base64
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import time
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException
from contextlib import asynccontextmanager
from fastapi.responses import FileResponse
from pydantic import Field, ValidationError

from ..execution.sandbox.sandbox_contract import (
    CALL_BYTES, FRAME_BYTES, INPUT_BYTES, LANGUAGES, MAX_INFLIGHT, OUTPUT_BYTES,
    CallFrame, FileName, Result, StrictModel, policy,
)

ROOT = Path("/isolated")
VOLUME = os.getenv("FMA_S4_VOLUME", "")
PROJECT = os.getenv("SANDBOX_PROJECT", "")
_NAME = re.compile(r"^[A-Za-z0-9][a-zA-Z0-9_.-]{0,95}$")


recovery_wakeup: asyncio.Event | None = None


@asynccontextmanager
async def lifespan(_):
    global recovery_wakeup
    recovery_wakeup = asyncio.Event()
    monitor = asyncio.create_task(reconcile_orphans()) if os.getenv("FMA_S4_SANDBOX") == "1" and ROOT.is_dir() else None
    try:
        yield
    finally:
        if monitor:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
        recovery_wakeup = None


router = APIRouter(prefix="/v2", lifespan=lifespan)


class Start(StrictModel):
    language: LANGUAGES
    image: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    fingerprint: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    deadline: float = Field(allow_inf_nan=False)
    code: str = Field(min_length=1, max_length=65000)
    inputs: dict
    materials: dict[str, FileName]
    files: dict[FileName, str] = Field(max_length=32)
    outputs: list[FileName] = Field(max_length=16)
    contracts: dict[str, str] = Field(max_length=32)
    in_flight: int = Field(default=MAX_INFLIGHT, ge=1, le=MAX_INFLIGHT)


class Reply(StrictModel):
    status: str = Field(pattern=r"^(ok|error)$")
    result: dict | None = None
    error: str | None = Field(default=None, max_length=100)


@dataclass
class Job:
    scope: UUID
    folder: Path
    spec: Start
    calls: dict = field(default_factory=dict)
    connected: bool = False
    finished_frame: bool = False
    last_seq: int = 0
    server: asyncio.AbstractServer | None = None
    watch: asyncio.Task | None = None


jobs: dict[UUID, Job] = {}
launch_lock = asyncio.Lock()


def environment():
    if os.getenv("FMA_S4_SANDBOX") != "1" or not PROJECT or not VOLUME or not ROOT.is_dir():
        raise HTTPException(503, "sandbox_unavailable")


def client():
    return httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds="/var/run/docker.sock"),
                             base_url="http://docker/v1.47", timeout=3)


def image_name(language):
    key = "JS" if language == "javascript" else "PY"
    return os.getenv("FMA_S4_" + key + "_IMAGE") or f"{PROJECT}-s4-{key.lower()}:local"


async def image_id(docker, language):
    response = await docker.get(f"/images/{image_name(language)}/json")
    response.raise_for_status()
    return response.json()["Id"]


@router.get("/ready")
async def ready():
    environment()
    try:
        async with client() as docker:
            volumes = await docker.get(f"/volumes/{VOLUME}")
            volumes.raise_for_status()
            images = {lang: await image_id(docker, lang) for lang in ("javascript", "python")}
    except (httpx.HTTPError, KeyError):
        raise HTTPException(503, "sandbox_unavailable") from None
    return {"images": images, "protocol_version": 1}


def safe_json(path, value):
    temp = path.with_suffix(".new")
    temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    temp.replace(path)


def state(folder):
    try:
        return json.loads((folder / "state.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise HTTPException(404, "sandbox_not_found") from None


def directory(identity):
    return ROOT / identity.hex


def container(identity):
    return f"{PROJECT}-s4-{identity.hex}"


def take_files(values, limit):
    raw = {}
    for name, encoded in values.items():
        if not _NAME.fullmatch(name):
            raise ValueError("invalid file")
        data = base64.b64decode(encoded, validate=True)
        if len(data) > limit:
            raise ValueError("file quota exceeded")
        limit -= len(data)
        raw[name] = data
    return raw


def serialize(frame):
    value = json.dumps(frame, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(value) > FRAME_BYTES:
        raise ValueError("frame too large")
    return struct.pack(">I", len(value)) + value


def capture(job, request):
    if job.finished_frame or job.calls or set(request) != {"type", "stage_id", "result", "files"}:
        raise ValueError("invalid result")
    result = Result.model_validate(request["result"])
    if not isinstance(request["files"], dict) or not request["files"].keys() <= set(job.spec.outputs):
        raise ValueError("invalid output manifest")
    files = take_files(request["files"], OUTPUT_BYTES)
    folder = job.folder / "export"
    for name, content in files.items():
        (folder / name).write_bytes(content)
    safe_json(job.folder / "result.json", {"result": result.model_dump(), "files": {
        name: {"bytes":len(value), "sha256":hashlib.sha256(value).hexdigest()}
        for name, value in files.items()}})
    job.finished_frame = True


async def connection(job, reader, writer):
    if job.connected:
        writer.close()
        return
    job.connected = True
    try:
        while True:
            head = await reader.readexactly(4)
            size = struct.unpack(">I", head)[0]
            if not 0 < size <= FRAME_BYTES:
                break
            packet = json.loads(await reader.readexactly(size))
            if not isinstance(packet, dict) or packet.get("stage_id") != str(job.scope):
                break
            if packet.get("type") == "result":
                capture(job, packet)
                break
            if packet.pop("type", None) != "call" or size > CALL_BYTES or job.spec.language != "javascript":
                break
            request = CallFrame.model_validate(packet)
            if request.call_seq <= job.last_seq:
                break
            job.last_seq = request.call_seq
            if job.spec.contracts.get(request.tool_ref) != request.schema_version:
                writer.write(serialize({"request_id": request.request_id, "status":"error", "error":"permission_denied"}))
            elif request.request_id in job.calls:
                break
            elif len(job.calls) >= job.spec.in_flight:
                writer.write(serialize({"request_id": request.request_id, "status":"error", "error":"tool_concurrency"}))
            else:
                job.calls[request.request_id] = (request, writer)
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError, ValueError, TypeError, ValidationError):
        pass
    finally:
        writer.close()


async def inspect_container(docker, identity):
    reply = await docker.get(f"/containers/{container(identity)}/json")
    if reply.status_code == 404:
        return None
    reply.raise_for_status()
    info = reply.json()
    labels = info.get("Config", {}).get("Labels") or {}
    if labels.get("fma.s4.execution") != str(identity) or labels.get("fma.s4.project") != PROJECT:
        raise HTTPException(409, "sandbox_identity_mismatch")
    return info["State"]


async def terminate(docker, identity):
    current = await inspect_container(docker, identity)
    if current and current["Running"]:
        response = await docker.post(f"/containers/{container(identity)}/kill")
        if response.status_code not in (204, 404, 409):
            response.raise_for_status()
    # Docker kill may return before the last process exits.
    for _ in range(30):
        current = await inspect_container(docker, identity)
        if not current or not current["Running"]:
            return
        await asyncio.sleep(.1)
    raise HTTPException(503, "sandbox_stop_unconfirmed")


def update(folder, status, **fields):
    previous = state(folder)
    safe_json(folder / "state.json", {**previous, **fields, "status": status})


async def watch(job):
    async with client() as docker:
        try:
            while state(job.folder)["status"] == "running":
                current = await inspect_container(docker, job.scope)
                if not current or not current["Running"]:
                    if current and current["ExitCode"] == 0:
                        for _ in range(10):
                            if (job.folder / "result.json").is_file():
                                break
                            await asyncio.sleep(.05)
                    valid = current and current["ExitCode"] == 0 and (job.folder / "result.json").is_file()
                    error = None if valid else ("sandbox_oom" if current and current["OOMKilled"] else "sandbox_program_failed")
                    update(job.folder, "exited", error=error, exit_code=current["ExitCode"] if current else None)
                    return
                if time.time() >= job.spec.deadline:
                    await terminate(docker, job.scope)
                    update(job.folder, "exited", error="sandbox_timeout")
                    return
                await asyncio.sleep(.15)
        except (httpx.HTTPError, HTTPException):
            # Retry reconciliation through inspect. Capacity is held until stop is observed.
            update(job.folder, "uncertain", error="sandbox_unavailable")
            if recovery_wakeup:
                recovery_wakeup.set()
        finally:
            if job.server:
                job.server.close()
                await job.server.wait_closed()
            if jobs.get(job.scope) is job:
                jobs.pop(job.scope, None)


async def recover(docker, identity, folder):
    saved = state(folder)
    current = await inspect_container(docker, identity)
    valid = (current and not current["Running"] and current["ExitCode"] == 0
             and (folder / "result.json").is_file())
    await terminate(docker, identity)
    # Fence a delayed start request before confirming that an uncertain job is over.
    if current:
        reply = await docker.delete(f"/containers/{container(identity)}")
        if reply.status_code != 404:
            reply.raise_for_status()
    job = jobs.pop(identity, None)
    if job and job.server:
        job.server.close()
        await job.server.wait_closed()
    error = "sandbox_timeout" if time.time() >= saved.get("deadline", float("inf")) else "sandbox_interrupted"
    update(folder, "exited", error=None if valid else error)


async def reconcile_once():
    async with launch_lock, client() as docker:
        for folder in ROOT.iterdir():
            if not re.fullmatch(r"[0-9a-f]{32}", folder.name) or not (folder / "state.json").is_file():
                continue
            identity = UUID(folder.name)
            job = jobs.get(identity)
            if job and job.watch and not job.watch.done():
                continue
            try:
                if state(folder)["status"] != "exited":
                    await recover(docker, identity, folder)
            except (httpx.HTTPError, HTTPException, OSError):
                # Keep the durable state active and continue with the other executions.
                continue


async def reconcile_orphans():
    while True:
        try:
            await reconcile_once()
        except (httpx.HTTPError, OSError):
            pass
        try:
            await asyncio.wait_for(recovery_wakeup.wait(), timeout=3)
        except TimeoutError:
            pass
        recovery_wakeup.clear()


@router.post("/executions/{identity}")
async def start(identity: UUID, spec: Start):
    environment()
    folder = directory(identity)
    async with launch_lock, client() as docker:
        if (folder / "state.json").exists():
            saved = state(folder)
            if saved["fingerprint"] != spec.fingerprint:
                raise HTTPException(409, "idempotency_conflict")
            return saved
        hard = policy(spec.language)
        if not time.time() < spec.deadline <= time.time() + hard.seconds + 1:
            raise HTTPException(422, "sandbox_timeout")
        if spec.language == "python" and spec.contracts:
            raise HTTPException(422, "permission_denied")
        if any(name in {"inputs.json", "control.json", "materials.json", "program.py", "program.mjs"}
               for name in spec.files) or not set(spec.materials.values()) <= spec.files.keys():
            raise HTTPException(422, "contract_violation")
        try:
            files = take_files(spec.files, INPUT_BYTES)
            extra = len(json.dumps(spec.inputs, ensure_ascii=False, allow_nan=False).encode()) + len(spec.code.encode())
            if sum(map(len, files.values())) + extra > INPUT_BYTES:
                raise ValueError("inputs exceed quota")
            if spec.image != await image_id(docker, spec.language):
                raise HTTPException(409, "sandbox_image_changed")
        except (ValueError, httpx.HTTPError):
            raise HTTPException(422, "sandbox_input_unavailable") from None

        for part in ("input", "channel", "export"):
            (folder / part).mkdir(parents=True, exist_ok=True)
        os.chmod(folder / "export", 0o700)
        source = folder / "input"
        program = "program.mjs" if spec.language == "javascript" else "program.py"
        (source / program).write_text(spec.code, encoding="utf-8")
        safe_json(source / "control.json", {"id":str(identity), "outputs":spec.outputs, "contracts":spec.contracts})
        safe_json(source / "inputs.json", spec.inputs)
        safe_json(source / "materials.json", {ref: "/input/" + name for ref, name in spec.materials.items()})
        for name, value in files.items():
            (source / name).write_bytes(value)
        safe_json(folder / "state.json", {"status":"starting", "fingerprint":spec.fingerprint,
                                         "deadline":spec.deadline, "error":None})
        job = Job(identity, folder, spec)
        channel = folder / "channel" / "runner.sock"
        channel.unlink(missing_ok=True)
        job.server = await asyncio.start_unix_server(lambda r,w: connection(job,r,w), path=channel)
        os.chmod(channel, 0o666)
        jobs[identity] = job
        host = {"NetworkMode":"none", "ReadonlyRootfs":True, "CapDrop":["ALL"], "Init":True,
                "SecurityOpt":["no-new-privileges:true"], "PidsLimit":64, "NanoCpus":hard.nano_cpus,
                "Memory":hard.memory, "MemorySwap":hard.memory,
                "Ulimits":[{"Name":"nofile","Soft":256,"Hard":256}],
                "Tmpfs":{"/tmp":"rw,noexec,nosuid,nodev,size=32m,mode=1777",
                         "/output":"rw,noexec,nosuid,nodev,size=32m,uid=10001,gid=10001,mode=0700"},
                "LogConfig":{"Type":"json-file","Config":{"max-size":"512k","max-file":"1"}},
                "Mounts":[{"Type":"volume","Source":VOLUME,"Target":"/"+part,"ReadOnly":True,
                           "VolumeOptions":{"Subpath":identity.hex+"/"+part}} for part in ("input","channel")]}
        try:
            created = await docker.post("/containers/create", params={"name":container(identity)}, json={
                "Image":spec.image,"User":"10001:10001","WorkingDir":"/output","HostConfig":host,
                "Labels":{"fma.s4.execution":str(identity),"fma.s4.project":PROJECT}})
            created.raise_for_status()
            if time.time() >= spec.deadline:
                raise HTTPException(422, "sandbox_timeout")
            async with asyncio.timeout(max(0, spec.deadline - time.time())):
                started = await docker.post(f"/containers/{container(identity)}/start")
                started.raise_for_status()
        except (httpx.HTTPError, TimeoutError):
            update(folder, "uncertain", error="sandbox_start_unconfirmed")
            job.server.close()
            if recovery_wakeup:
                recovery_wakeup.set()
            raise HTTPException(503, "sandbox_start_unconfirmed") from None
        update(folder, "running")
        job.watch = asyncio.create_task(watch(job))
        return state(folder)


@router.get("/executions/{identity}")
async def inspect(identity: UUID):
    folder = directory(identity)
    latest = state(folder)
    job = jobs.get(identity)
    if latest["status"] in ("starting", "running", "uncertain") and (
            job is None or job.watch is None or job.watch.done()):
        async with launch_lock, client() as docker:
            latest = state(folder)
            job = jobs.get(identity)
            if latest["status"] in ("starting", "running", "uncertain") and (
                    job is None or job.watch is None or job.watch.done()):
                await recover(docker, identity, folder)
                latest = state(folder)
    latest["calls"] = [request.model_dump(mode="json") for request, _ in job.calls.values()] if (
        job and latest["status"] == "running") else []
    if latest["status"] == "exited" and not latest["error"]:
        latest.update(json.loads((folder / "result.json").read_text(encoding="utf-8")))
    return latest


@router.post("/executions/{identity}/calls/{request_id}")
async def respond(identity: UUID, request_id: str, reply: Reply):
    job = jobs.get(identity)
    if not job or request_id not in job.calls:
        raise HTTPException(404, "sandbox_call_not_found")
    _, writer = job.calls.pop(request_id)
    try:
        writer.write(serialize({"request_id":request_id, **reply.model_dump()}))
        await writer.drain()
    except (ConnectionError, ValueError):
        raise HTTPException(409, "sandbox_disconnected") from None
    return {"status":"sent"}


@router.get("/executions/{identity}/files/{name}")
async def read_file(identity: UUID, name: FileName):
    folder = directory(identity)
    if state(folder)["status"] != "exited" or not (folder / "export" / name).is_file():
        raise HTTPException(404, "sandbox_output_not_found")
    return FileResponse(folder / "export" / name, media_type="application/octet-stream")


@router.post("/executions/{identity}/stop")
async def stop(identity: UUID):
    folder = directory(identity)
    async with launch_lock, client() as docker:
        if state(folder)["status"] in {"starting", "uncertain"}:
            await recover(docker, identity, folder)
        else:
            await terminate(docker, identity)
        job = jobs.get(identity)
        if job and job.watch:
            job.watch.cancel()
            await asyncio.gather(job.watch, return_exceptions=True)
        if not (folder / "state.json").exists():
            raise HTTPException(404, "sandbox_not_found")
        if state(folder)["status"] != "exited":
            update(folder, "exited", error="sandbox_cancelled")
        return state(folder)


@router.delete("/executions/{identity}")
async def release(identity: UUID):
    folder = directory(identity)
    async with launch_lock, client() as docker:
        if (folder / "state.json").exists() and state(folder)["status"] != "exited":
            raise HTTPException(409, "sandbox_still_running")
        current = await inspect_container(docker, identity)
        if current and current["Running"]:
            raise HTTPException(409, "sandbox_still_running")
        if current:
            reply = await docker.delete(f"/containers/{container(identity)}")
            reply.raise_for_status()
        job = jobs.pop(identity, None)
        if job and job.server:
            job.server.close()
        if folder.exists():
            shutil.rmtree(folder)
    return {"status":"released"}
