"""Exercise a real report workflow in a dedicated acceptance deployment."""

import argparse
from datetime import datetime
from zoneinfo import ZoneInfo
import hashlib
from io import BytesIO
import json
from time import monotonic, sleep
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from uuid import uuid4
from zipfile import ZipFile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--plan", help="resume an existing acceptance plan before the first decision")
    parser.add_argument("--as-of", default=datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat())
    parser.add_argument("--review", action="store_true")
    parser.add_argument("--valuation", action="store_true")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}/api/v1"

    def api(path, data=None, raw=False):
        req = Request(
            base + path,
            data=None if data is None else json.dumps(data).encode(),
            headers={"Content-Type": "application/json"},
        )
        from http.client import RemoteDisconnected
        from urllib.error import URLError

        for attempt in range(3):
            try:
                with urlopen(req, timeout=45) as r:
                    return r.read() if raw else json.load(r)
            except HTTPError:
                raise
            except (RemoteDisconnected, URLError, TimeoutError):
                if data is not None or attempt == 2:
                    raise
                sleep(2)

    def denied(path, code, data=None):
        try:
            api(path, data)
        except HTTPError as exc:
            assert json.load(exc)["error"]["code"] == code, path
        else:
            raise AssertionError(path)

    if args.plan:
        pid = args.plan
    else:
        ws = api("/workspaces", {"name": "七章点评验收 " + uuid4().hex[:8]})["id"]
        th = api("/threads", {"workspace_id": ws, "title": "贵州茅台点评审批"})["id"]
        pid = api(
            "/plans",
            {
                "workspace_id": ws,
                "origin_thread_id": th,
                "source": "workflow",
                "template": "report_comment",
                "title": "贵州茅台个股点评",
                "mode_rationale": "七章点评及审批交付",
                "inputs": {"ticker": "600519.SH", "as_of": args.as_of},
                "activated_optional_task_keys": (["review"] if args.review else [])
                + (["valuation"] if args.valuation else []),
            },
        )["id"]
        print("workspace", ws, "thread", th, flush=True)
    path = "/plans/" + pid
    print("plan", pid, flush=True)

    def wait_for(status, reason=None):
        deadline = monotonic() + 600
        last = None
        while monotonic() < deadline:
            p = api(path)
            current = [(t["task_key"], t["status"], t["last_error"]) for t in p["tasks"]]
            if current != last:
                print(current, flush=True)
                last = current
            if p["status"] == status and (reason is None or p["waiting_reason"] == reason):
                return p
            if args.review and (p["status"], p["waiting_reason"]) == ("waiting", "needs_attention"):
                reviewer = next(t for t in p["tasks"] if t["task_key"] == "review")
                if reviewer["status"] == "SUCCEEDED":
                    review = api("/tasks/" + reviewer["id"])["task_runs"][0]["output_ports"]["verdict"]
                    assert review["status"] == "request_revision" and review["findings"]
                    current_draft = api("/artifacts/" + review["artifact_id"])
                    assert (
                        current_draft["version"] == review["artifact_version"]
                        and not current_draft["exportable"]
                    )
                    assert not api(path + "/approvals?status=pending")["items"]
                    assert next(t for t in p["tasks"] if t["task_key"] == "render")["status"] == "PENDING"
                    if args.valuation:
                        compiled = api("/artifacts/" + current_draft["compiled_artifact_id"] + "/content")
                        assert any("static_pe" in c["fact_ids"] for c in compiled["claims"])
                    print("review requested revision; publication blocked", review["artifact_id"], flush=True)
                    return None
            if p["status"] in {"failed", "cancelled", "waiting"}:
                raise AssertionError((p["status"], p["waiting_reason"], current))
            sleep(1)
        raise TimeoutError(pid)

    first = wait_for("waiting", "approval")
    if first is None:
        return
    reviewer = "/approvals/"
    rejected = api(path + "/approvals?status=rejected")["items"]
    a = rejected[-1] if rejected else api(path + "/approvals?status=pending")["items"][0]
    old = "/artifacts/" + a["artifact_id"]
    denied(old + "/content?download=1", "artifact_not_exportable")
    assert len(a["gate_summary"]) == 3 and all(c["ok"] for c in a["gate_summary"])
    denied(path + "/tasks/" + a["task_id"] + "/degrade", "forbidden", {})
    if not rejected:
        api(
            reviewer + a["id"] + "/decision",
            {"decision": "reject", "comment": "请在风险提示章补充快照时点与财报口径的差异。"},
        )
        denied(
            reviewer + a["id"] + "/decision",
            "approval_not_pending",
            {"decision": "approve", "comment": "迟到决定"},
        )
        writer = next(t for t in first["tasks"] if t["task_key"] == "draft")
        api(
            path + "/tasks/" + writer["id"] + "/revise",
            {"feedback": "风险提示章说明快照时点与财报口径的差异。"},
        )
        if wait_for("waiting", "approval") is None:
            return
    b = api(path + "/approvals?status=pending")["items"][0]
    assert b["artifact_version"] == a["artifact_version"] + 1 and b["id"] != a["id"]
    response = api(
        reviewer + b["id"] + "/decision", {"decision": "approve", "comment": "已核对新版内容与来源，同意发布。"}
    )
    assert response["resume"]["render_task_id"] and response["plan"]["id"] == pid
    wait_for("succeeded")
    draft = api("/artifacts/" + b["artifact_id"])
    assert draft["exportable"] and set(draft["final_artifacts"]) == {"final_md", "final_docx", "final_pdf"}
    text = api("/artifacts/" + draft["id"] + "/content", raw=True)
    assert hashlib.sha256(text).hexdigest() == b["artifact_content_hash"]
    assert text.decode().count("## ") == 7
    for kind, ref in draft["final_artifacts"].items():
        blob = api("/artifacts/" + ref["artifact_id"] + "/content?download=1", raw=True)
        assert "sha256:" + hashlib.sha256(blob).hexdigest() == ref["content_hash"]
        if kind == "final_md":
            assert blob == text
        elif kind == "final_docx":
            assert "财务分析".encode() in ZipFile(BytesIO(blob)).read("word/document.xml")
        else:
            assert blob.startswith(b"%PDF-") and b"%%EOF" in blob[-80:]
    chain = api("/artifacts/" + draft["id"] + "/provenance?download=1")
    assert chain["facts"] and chain["claims"] and chain["evidence"] and chain["provenance"]
    if args.valuation:
        assert any("static_pe" in c["fact_ids"] for c in chain["claims"])
    if args.review:
        assert b["review_verdict"]["status"] in {"pass", "pass_with_notes"}
    assert api(old + "/provenance")["items"] and not api(old)["exportable"]
    denied(old + "/content?download=1", "artifact_not_exportable")
    print("verified", a["id"], b["id"], draft["id"], "claims", len(chain["claims"]), flush=True)


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
