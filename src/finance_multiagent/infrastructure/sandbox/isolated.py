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

from finance_multiagent.harness.ports.sandbox import CALL_BYTES
from finance_multiagent.harness.ports.sandbox import FRAME_BYTES
from finance_multiagent.harness.ports.sandbox import LANGUAGES
from finance_multiagent.harness.ports.sandbox import MAX_INFLIGHT
from finance_multiagent.harness.ports.sandbox import CallFrame
from finance_multiagent.harness.ports.sandbox import FileName
from finance_multiagent.harness.ports.sandbox import StrictModel
from finance_multiagent.harness.ports.sandbox import ProgramDiagnostic
from finance_multiagent.infrastructure.sandbox.wire import policy
from finance_multiagent.infrastructure.sandbox.wire import wire_policy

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
    prepared: bool = False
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
    key = {"javascript": "JS", "python": "PY", "bash": "BASH"}[language]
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
            images = {}
            for language in ("bash", "javascript", "python"):
                try:
                    images[language] = await image_id(docker, language)
                except httpx.HTTPError:
                    pass
            if not images:
                raise HTTPException(503, "sandbox_unavailable")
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
    wire = wire_policy(job.spec.language)
    recovery = None
    try:
        result = wire.result_model.model_validate(request["result"])
    except ValidationError as error:
        expected = {'missing': 'required field', 'extra_forbidden': 'remove this field',
                    'string_type': 'string', 'string_too_long': 'string within declared length limit',
                    'string_too_short': 'non-empty string'}
        issues = [{'path': '.'.join(str(part) for part in issue['loc'])[:128],
                   'error': issue['type'], 'expected': expected.get(issue['type'], 'value matching result schema')}
                  for issue in error.errors(include_input=False, include_context=False, include_url=False)[:8]]
        diagnostic = ProgramDiagnostic(kind='ValidationError', code='result_contract_invalid', issues=issues)
        safe_json(job.folder / 'diagnostic.json', diagnostic.model_dump())
        errors = error.errors(include_input=False, include_context=False, include_url=False)
        if job.spec.language != 'javascript' or not all(
                item['type'] == 'extra_forbidden' and len(item['loc']) == 1 for item in errors):
            job.finished_frame = True
            raise
        # Repair only the transport envelope. Business JSON and file validation
        # are unchanged, and the successful computation is never executed again.
        result = wire.result_model.model_validate({
            key: value for key, value in request['result'].items() if key in wire.result_model.model_fields})
        recovery = diagnostic.model_dump()
    if not isinstance(request["files"], dict) or not request["files"].keys() <= set(job.spec.outputs):
        raise ValueError("invalid output manifest")
    files = take_files(request["files"], wire.output_bytes)
    folder = job.folder / "export"
    for name, content in files.items():
        (folder / name).write_bytes(content)
    safe_json(job.folder / "result.json", {**({'envelope_recovery': recovery} if recovery else {}),
        "result": result.model_dump(), "files": {
        name: {"bytes":len(value), "sha256":hashlib.sha256(value).hexdigest()}
        for name, value in files.items()}})
    job.finished_frame = True


async def connection(job, reader, writer):
    if job.connected:
        writer.close()
        return
    job.connected = True
    wire = wire_policy(job.spec.language)
    try:
        while True:
            head = await reader.readexactly(4)
            size = struct.unpack(">I", head)[0]
            if not 0 < size <= wire.frame_bytes:
                break
            packet = json.loads(await reader.readexactly(size))
            if not isinstance(packet, dict) or packet.get("stage_id") != str(job.scope):
                break
            if packet.get("type") == "result":
                capture(job, packet)
                break
            if packet.get("type") == "failure":
                if set(packet) != {'type', 'stage_id', 'diagnostic'} or job.finished_frame:
                    break
                diagnostic = ProgramDiagnostic.model_validate(packet['diagnostic'])
                safe_json(job.folder / 'diagnostic.json', diagnostic.model_dump())
                job.finished_frame = True
                break
            if packet.pop("type", None) != "call" or size > CALL_BYTES or not wire.supports_calls:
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
                if getattr(job, 'prepared', False):
                    # Docker notification only wakes the watcher. Inspect still confirms exit and identity.
                    try:
                        reply = await docker.post(f"/containers/{container(job.scope)}/wait",
                                                  timeout=min(2.0, max(.01, job.spec.deadline - time.time())))
                        reply.raise_for_status()
                    except httpx.HTTPError:
                        await asyncio.sleep(.015)
                else:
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
                saved = state(folder)
                if saved["status"] == "prepared" and time.time() < saved["deadline"]:
                    continue
                if saved["status"] != "exited":
                    await recover(docker, identity, folder)
                    if saved["status"] in {"prepared", "preparing"}:
                        shutil.rmtree(folder)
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


def check_capacity():
    active = sum(1 for item in ROOT.iterdir()
                 if re.fullmatch(r"[0-9a-f]{32}", item.name) and (item / "state.json").is_file()
                 and state(item)["status"] != "exited")
    if active >= int(os.getenv("FMA_S4_GLOBAL_SLOTS", "4")):
        raise HTTPException(409, "sandbox_capacity")


async def create_container(docker, identity, image, hard, wire):
    host = {"NetworkMode":"none", "ReadonlyRootfs":True, "CapDrop":["ALL"], "Init":True,
            "SecurityOpt":["no-new-privileges:true"], "PidsLimit":64, "NanoCpus":hard.nano_cpus,
            "Memory":hard.memory, "MemorySwap":hard.memory,
            "Ulimits":[{"Name":"nofile","Soft":256,"Hard":256}],
            "Tmpfs":{"/tmp":"rw,noexec,nosuid,nodev,size=32m,mode=1777",
                     "/output":wire.output_tmpfs},
            "LogConfig":{"Type":"json-file","Config":{"max-size":"512k","max-file":"1"}},
            "Mounts":[{"Type":"volume","Source":VOLUME,"Target":"/"+part,"ReadOnly":True,
                       "VolumeOptions":{"Subpath":identity.hex+"/"+part}} for part in ("input","channel")]}
    created = await docker.post("/containers/create", params={"name":container(identity)}, json={
            "Image":image,"User":"10001:10001","WorkingDir":"/output","HostConfig":host,
            "Labels":{"fma.s4.execution":str(identity),"fma.s4.project":PROJECT}})
    created.raise_for_status()


@router.post("/executions/{identity}/prepare")
async def prepare(identity: UUID):
    """Reserve one empty stopped JS container. Never accept files, code or credentials here."""
    environment()
    if os.getenv("FMA_S4_PREPARE_JS") != "1":
        raise HTTPException(404, "sandbox_unavailable")
    folder = directory(identity)
    async with launch_lock, client() as docker:
        if folder.exists():
            raise HTTPException(409, "idempotency_conflict")
        check_capacity()
        image = await image_id(docker, "javascript")
        for part in ("input", "channel"):
            (folder / part).mkdir(parents=True)
        safe_json(folder / "state.json", {"status": "preparing", "image": image, "deadline": time.time()+120})
        try:
            await create_container(docker, identity, image, policy("javascript"), wire_policy("javascript"))
        except httpx.HTTPError:
            if recovery_wakeup:
                recovery_wakeup.set()
            raise HTTPException(503, "sandbox_start_unconfirmed") from None
        update(folder, "prepared")
        return state(folder)


@router.post("/executions/{identity}")
async def start(identity: UUID, spec: Start):
    environment()
    folder = directory(identity)
    async with launch_lock, client() as docker:
        prepared = False
        if (folder / "state.json").exists():
            saved = state(folder)
            if saved["status"] == "prepared":
                if spec.language != "javascript" or spec.image != saved["image"]:
                    raise HTTPException(409, "sandbox_image_changed")
                if time.time() >= saved["deadline"]:
                    raise HTTPException(422, "sandbox_timeout")
                current = await inspect_container(docker, identity)
                if not current or current.get("Status") != "created":
                    raise HTTPException(409, "sandbox_identity_mismatch")
                prepared = True
            elif saved.get("fingerprint") != spec.fingerprint:
                raise HTTPException(409, "idempotency_conflict")
            else:
                return saved
        if not prepared:
            check_capacity()
        hard = policy(spec.language)
        wire = wire_policy(spec.language)
        if not time.time() < spec.deadline <= time.time() + hard.seconds + 1:
            raise HTTPException(422, "sandbox_timeout")
        if not wire.supports_calls and spec.contracts:
            raise HTTPException(422, "permission_denied")
        if any(name in {"inputs.json", "control.json", "materials.json", "program.py", "program.mjs", "program.sh"}
               for name in spec.files) or not set(spec.materials.values()) <= spec.files.keys():
            raise HTTPException(422, "contract_violation")
        try:
            input_limit = wire.input_bytes
            files = take_files(spec.files, input_limit)
            extra = len(json.dumps(spec.inputs, ensure_ascii=False, allow_nan=False).encode()) + len(spec.code.encode())
            if sum(map(len, files.values())) + extra > input_limit:
                raise ValueError("inputs exceed quota")
            if spec.image != await image_id(docker, spec.language):
                raise HTTPException(409, "sandbox_image_changed")
        except (ValueError, httpx.HTTPError):
            raise HTTPException(422, "sandbox_input_unavailable") from None

        for part in ("input", "channel", "export"):
            (folder / part).mkdir(parents=True, exist_ok=True)
        os.chmod(folder / "export", 0o700)
        source = folder / "input"
        program = wire.program_name
        (source / program).write_text(spec.code, encoding="utf-8")
        safe_json(source / "control.json", {"id":str(identity), "outputs":spec.outputs, "contracts":spec.contracts,
                  **({"in_flight": spec.in_flight} if spec.language == "javascript" else {})})
        safe_json(source / "inputs.json", spec.inputs)
        safe_json(source / "materials.json", {ref: "/input/" + name for ref, name in spec.materials.items()})
        for name, value in files.items():
            (source / name).write_bytes(value)
        safe_json(folder / "state.json", {"status":"starting", "fingerprint":spec.fingerprint,
                                         "deadline":spec.deadline, "error":None})
        job = Job(identity, folder, spec)
        job.prepared = prepared
        channel = folder / "channel" / "runner.sock"
        channel.unlink(missing_ok=True)
        job.server = await asyncio.start_unix_server(lambda r,w: connection(job,r,w), path=channel)
        os.chmod(channel, 0o666)
        jobs[identity] = job
        try:
            if not prepared:
                await create_container(docker, identity, spec.image, hard, wire)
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
    if latest['status'] == 'exited' and (folder / 'diagnostic.json').is_file():
        latest['diagnostic'] = ProgramDiagnostic.model_validate_json(
            (folder / 'diagnostic.json').read_text(encoding='utf-8')).model_dump()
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
