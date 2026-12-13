"""Run inside an isolated P0 job-worker with the public ID of an approved report Plan."""

import json
import math
import sys
from threading import Event, Thread as Listener
from time import monotonic, sleep, time_ns
from uuid import uuid4

import httpx
from sqlalchemy import select, text
from finance_multiagent.infrastructure.persistence.models.models import Artifact
from finance_multiagent.infrastructure.persistence.models.models import Plan
from finance_multiagent.infrastructure.persistence.session import session_factory
from finance_multiagent.infrastructure.events.streams import append_event
from finance_multiagent.infrastructure.events.streams import lock_thread
from finance_multiagent.infrastructure.events.streams import publish_thread
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.application.delivery.reports import reports
from finance_multiagent.application.research import skill_bundles as skills
from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
from finance_multiagent.application.sources.service import SourceService


def p95(values):
    return round(sorted(values)[math.ceil(0.95 * len(values)) - 1], 2)


def main(pid):
    base = "http://web/api/v1"
    with httpx.Client(trust_env=False, timeout=15) as http:
        workspace = http.post(base + "/workspaces", json={"name": "延迟测量 " + uuid4().hex[:10]}).json()["id"]
        ws = decode_id("ws", workspace)
        tid = http.post(base + "/threads", json={"workspace_id": workspace, "title": "事件延迟"}).json()["id"]
        ident = decode_id("th", tid)
        ready = Event()
        observed = {}

        def listen():
            with http.stream("GET", base + "/threads/" + tid + "/events") as stream:
                stream.raise_for_status()
                ready.set()
                for line in stream.iter_lines():
                    if line.startswith("data: "):
                        data = json.loads(line[6:])
                        if "sample" in data:
                            observed[data["sample"]] = time_ns()
                            if len(observed) == 24:
                                return

        listener = Listener(target=listen, daemon=True)
        listener.start()
        assert ready.wait(10)
        sleep(0.35)
        saved = {}
        writes = []
        with session_factory()() as db:
            for i in range(24):
                start = monotonic()
                lock_thread(db, ident)
                fields = append_event(
                    db,
                    workspace_id=ws,
                    thread_id=ident,
                    turn_id=None,
                    event_type="qa.sample",
                    fields={"sample": i},
                )
                db.commit()
                saved[i] = time_ns()
                writes.append((monotonic() - start) * 1000)
                publish_thread(ident, "qa.sample", fields, persistent=True)
                sleep(0.025)
        listener.join(12)
        assert len(observed) == 24
        print(
            json.dumps(
                {
                    "events": 24,
                    "write_p95_ms": p95(writes),
                    "sse_p95_ms": p95([(observed[i] - saved[i]) / 1e6 for i in saved]),
                }
            ),
            flush=True,
        )
        with session_factory()() as db:
            p = db.get(Plan, decode_id("pl", pid))
            draft = db.scalar(
                select(Artifact).where(Artifact.plan_id == p.id, Artifact.kind == "draft", Artifact.is_current)
            )
            _, bundle = skills.resolve(db, "report_comment", fingerprint=p.template_bundle_ref["fingerprint"])
            template = skills.read_file(bundle, "templates/comment_report.docx")
            md = read_artifact(draft).decode()
            from tempfile import TemporaryDirectory
            from pathlib import Path

            times = []
            with TemporaryDirectory() as folder:
                for _ in range(12):
                    start = monotonic()
                    reports.render_docx(template, p, md, Path(folder) / "report.docx")
                    times.append((monotonic() - start) * 1000)
            print(json.dumps({"docx_n": 12, "docx_render_p95_ms": p95(times)}), flush=True)
            times = []
            for i in range(5):
                start = monotonic()
                output = reports.render_formats(template, p, md)
                assert output["final_docx"][:2] == b"PK" and output["final_pdf"][:5] == b"%PDF-"
                times.append((monotonic() - start) * 1000)
            print(
                json.dumps({"uncached_full_render_n": 5, "uncached_full_render_p95_ms": p95(times)}), flush=True
            )
            waits = (
                db.execute(
                    text(
                        "SELECT extract(epoch from(started_at-created_at))*1000 FROM turns WHERE started_at IS NOT NULL"
                    )
                )
                .scalars()
                .all()
            )
            if waits:
                print(
                    json.dumps({"queue_n": len(waits), "queue_p95_ms": p95(list(map(float, waits)))}),
                    flush=True,
                )
        for sub in ("skills", "data"):
            (Path("/staging") / ws.hex / sub).mkdir(parents=True, exist_ok=True)
        with httpx.Client(transport=httpx.HTTPTransport(uds="/broker/service.sock"), timeout=30) as broker:
            times = []
            overhead = []
            for _ in range(6):
                start = monotonic()
                r = broker.post("http://sandbox/execute", json={"workspace": str(ws), "code": "print(42)"})
                r.raise_for_status()
                times.append((monotonic() - start) * 1000)
                overhead.append(times[-1] - r.json()["duration_ms"])
            print(
                json.dumps({"sandbox_cold_ms": round(times[0], 2), "sandbox_warm_exec_p95_ms": p95(times[1:]),
                            "sandbox_warm_transport_p95_ms": p95(overhead[1:])}),
                flush=True,
            )
        with session_factory()() as s:
            times = []
            registry = SourceService()
            for i in range(7):
                start = monotonic()
                result = registry.call(
                    s,
                    connector_name="fuyao",
                    original_name="get_a_share_prices_snapshot",
                    params={"thscodes": "600519.SH"},
                    workspace_id=ws,
                    turn_id=None,
                    plan_id=None,
                    task_run_id=None,
                    agent="data-research",
                )
                if result["cache_hit"]:
                    times.append((monotonic() - start) * 1000)
            if times:
                print(json.dumps({"cache_hit_n": len(times), "cache_hit_p95_ms": p95(times)}), flush=True)


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main(sys.argv[1])
