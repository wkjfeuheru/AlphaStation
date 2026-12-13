"""Stage four live acceptance. Creates isolated workspaces; requires real configured services."""

import argparse
import hashlib
import json
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--extended", action="store_true", help="also verify provider-backed retry and append")
    parser.add_argument(
        "--revision", action="store_true", help="verify versioned artifacts after a successful node is revised"
    )
    config = parser.parse_args()
    base = f"http://127.0.0.1:{config.port}/api/v1"

    def api(path, body=None, headers=None, raw=False, method=None):
        request = Request(
            base + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json", **(headers or {})},
            method=method,
        )
        try:
            with urlopen(request, timeout=45) as response:
                return response.read() if raw else json.load(response)
        except HTTPError as exc:
            raise AssertionError((path, exc.code, exc.read(500).decode(errors="replace"))) from exc

    def wait(plan, done, timeout=360):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            current = api("/plans/" + plan["id"])
            if done(current):
                return current
            time.sleep(0.5)
        raise AssertionError(
            (
                "timeout",
                current["status"],
                [(t["task_key"], t["status"], t["last_error"]) for t in current["tasks"]],
            )
        )

    ws = api("/workspaces", {"name": "四阶段验收 " + uuid4().hex[:8]})["id"]
    catalog = api("/skills")["items"]
    assert len(catalog) == 8 and len(api("/skills?user_selectable=true")["items"]) == 5
    for skill in catalog:
        path = "/skills/" + skill["name"] + "/versions/" + skill["fingerprint"]
        version = api(path)
        h = next(x["sha256"] for x in version["files"] if x["path"] == "SKILL.md")
        assert hashlib.sha256(api(path + "/files/SKILL.md", raw=True)).hexdigest() == h
    print("workspace", ws, "verified 8 bundle hashes", flush=True)

    def task(key, profile, objective, outputs, **kwargs):
        return {
            "task_key": key,
            "kind": "agent",
            "profile": profile,
            "brief": {"objective": objective},
            "outputs_spec": outputs,
            **kwargs,
        }

    def graph(nodes, evaluator):
        return {
            "workspace_id": ws,
            "source": "delegated",
            "mode_rationale": "独立计算与判定",
            "inputs": {"quantity": 17},
            "tasks": nodes,
            "evaluator_task_key": evaluator,
            "title": "沙箱计算与验收",
        }

    if config.revision:
        author = task(
            "author",
            "leader",
            "返回文字摘要：样本为 17。",
            {"summary": "text"},
            tool_grant={"capabilities": []},
        )
        sibling = dict(author, task_key="sibling")
        blocked = task(
            "blocked",
            "industry_analyst",
            "复核行业",
            {"memo": "text"},
            deps=["author"],
            skill="industry_research",
            tool_grant={"capabilities": ["data.disclosure"]},
        )
        evaluator = task("review", "leader", "核对摘要", {"verdict": "json"}, deps=["blocked", "sibling"])
        p = api("/plans", graph([author, sibling, blocked, evaluator], "review"))

        def attention():
            return wait(p, lambda row: row["waiting_reason"] == "needs_attention")

        def nodes(row):
            return {t["task_key"]: t for t in row["tasks"]}

        first = nodes(attention())
        result = api(
            "/plans/" + p["id"] + "/tasks/" + first["author"]["id"] + "/revise",
            {"feedback": "重新核对摘要，写明样本值。"},
        )
        assert set(result["invalidated_task_ids"]) == {first[k]["id"] for k in ("author", "blocked", "review")}
        current = nodes(attention())
        assert current["sibling"]["current_task_run_id"] == first["sibling"]["current_task_run_id"]
        runs = api("/tasks/" + current["author"]["id"])["task_runs"]
        assert len(runs) == 2 and runs[1]["superseded_by"] == runs[0]["id"] and runs[0]["status"] == "succeeded"
        arts = api("/plans/" + p["id"] + "/artifacts")["items"]
        author_artifact = next(a for a in arts if a["task_id"] == current["author"]["id"])
        versions_path = "/artifacts/" + author_artifact["id"] + "/versions"
        versions = api(versions_path)["items"]
        assert [a["version"] for a in versions] == [2, 1] and [a["is_current"] for a in versions] == [
            True,
            False,
        ]
        from urllib.parse import quote

        first_page = api(versions_path + "?limit=1")
        assert (
            api(versions_path + "?limit=1&cursor=" + quote(first_page["next_cursor"]))["items"] == versions[1:]
        )
        for a in versions:
            assert (
                hashlib.sha256(api("/artifacts/" + a["id"] + "/content", raw=True)).hexdigest() == a["sha256"]
            )
        api("/plans/" + p["id"] + "/cancel", {"reason": "修订历史核验完成"})
        print("revision preserved sibling and two immutable versions", p["id"], flush=True)
        return

    compute = task(
        "compute",
        "financial-analysis",
        "必须调用 py_exec 执行 Python 计算 17*19，返回 analysis 对象，含整数 value 和容器内真实 uid（os.getuid）。",
        {"analysis": "artifact"},
        skill="financial_analysis",
    )
    check = task(
        "check",
        "leader",
        "核对输入产物中的 value=323、uid=10001。两者都相等才满足。",
        {"verdict": "json"},
        deps=["compute"],
        input_bindings={"calculation": {"kind": "task_output", "task_key": "compute", "port": "analysis"}},
        tool_grant={"capabilities": []},
    )
    body = graph([compute, check], "check")
    key = uuid4().hex
    p = api("/plans", body, {"Idempotency-Key": key})
    assert api("/plans", body, {"Idempotency-Key": key})["id"] == p["id"]
    print("live DAG", p["id"], flush=True)
    final = wait(p, lambda x: x["status"] in {"succeeded", "failed", "waiting"})
    assert final["status"] == "succeeded", (
        final["status"],
        final["waiting_reason"],
        [(t["task_key"], t["last_error"]) for t in final["tasks"]],
    )
    assert len(final["dependencies"]) == 1 and final["completion_verdict"]["satisfied"] is True
    art = next(a for a in api("/plans/" + p["id"] + "/artifacts")["items"] if a["kind"] == "analysis")
    raw = api("/artifacts/" + art["id"] + "/content", raw=True)
    result = json.loads(raw)
    assert (
        result["value"] == 323 and result["uid"] == 10001 and hashlib.sha256(raw).hexdigest() == art["sha256"]
    ), result
    versions = api("/artifacts/" + art["id"] + "/versions")["items"]
    assert versions[0]["id"] == art["id"]
    events_url = base + "/plans/" + p["id"] + "/events"

    def replay(after):
        ids = []
        with urlopen(Request(events_url, headers={"Last-Event-ID": str(after)}), timeout=30) as stream:
            for line in stream:
                if line.startswith(b"id:"):
                    ids.append(int(line[3:]))
                if line.strip() == b"event: plan.succeeded":
                    return ids
        raise AssertionError("事件流提前结束")

    history = replay(0)
    assert history == list(range(1, history[-1] + 1))
    assert replay(history[-2]) == [history[-1]]
    print("sandbox and named ports", art["id"], art["sha256"], "events", len(history), flush=True)

    blocked = task(
        "industry",
        "industry_analyst",
        "分析行业资料",
        {"memo": "text"},
        skill="industry_research",
        tool_grant={"capabilities": ["data.disclosure"]},
    )
    end = task("accept", "leader", "核对研究资料", {"verdict": "json"}, deps=["industry"])
    b = api("/plans", graph([blocked, end], "accept"))
    b = wait(b, lambda x: x["status"] == "waiting")
    first = next(t for t in b["tasks"] if t["task_key"] == "industry")
    assert first["last_error"] == "capability_unavailable" and not api("/tasks/" + first["id"])["task_runs"]
    api("/plans/" + b["id"] + "/tasks/" + first["id"] + "/retry", {})
    b = wait(b, lambda x: x["status"] == "waiting")
    revision = api("/plans/" + b["id"] + "/tasks/" + first["id"] + "/revise", {"feedback": "复核数据授权"})
    assert set(revision["invalidated_task_ids"]) == {t["id"] for t in b["tasks"]}
    b = wait(b, lambda x: x["status"] == "waiting")
    api("/plans/" + b["id"] + "/cancel", {"reason": "验证保留原终态"})
    states = {t["task_key"]: t["status"] for t in api("/plans/" + b["id"])["tasks"]}
    assert states == {"industry": "FAILED", "accept": "CANCELLED"}, states
    print("capability gate, retry, revision and cancellation", b["id"], flush=True)

    paused = api("/plans", body)
    api("/plans/" + paused["id"] + "/pause", {})
    wait(paused, lambda x: x["waiting_reason"] == "paused")
    api("/plans/" + paused["id"] + "/resume", {})
    active = wait(paused, lambda x: any(t["status"] == "RUNNING" for t in x["tasks"]))
    api("/plans/" + active["id"] + "/cancel", {})
    time.sleep(12)
    saved = api("/plans/" + active["id"])
    assert saved["status"] == "cancelled" and not any(t["status"] == "RUNNING" for t in saved["tasks"])
    print("pause, resume, cancellation during execution", active["id"], flush=True)

    w = api(
        "/plans",
        {
            "workspace_id": ws,
            "source": "workflow",
            "template": "report_comment",
            "mode_rationale": "标准点评模板",
            "inputs": {"ticker": "600519.SH", "as_of": "2026-11-28"},
            "activated_optional_task_keys": ["review"],
        },
    )
    detail = api("/plans/" + w["id"])
    assert len(detail["tasks"]) == 8 and detail["template_snapshot_hash"]
    api("/plans/" + w["id"] + "/cancel", {"reason": "模板实例化验收完成"})
    print("workflow snapshot", w["id"], flush=True)
    if config.extended:
        original = api("/connectors/financekb")["enabled_tools"]
        try:
            api("/connectors/financekb", {"enabled_tools": []}, method="PATCH")
            fetch = task(
                "fetch",
                "data-research",
                "请调用一次 fuyao 的 get_a_share_prices_snapshot，查询贵州茅台 600519.SH 的价格快照。返回简短 summary。",
                {"summary": "text"},
                skill="evidence_research",
            )
            no = task(
                "review_first",
                "leader",
                "输入材料缺少对照样本，本轮验收必须给出 satisfied=false，说明需追加对照。",
                {"verdict": "json"},
                deps=["fetch"],
                tool_grant={"capabilities": []},
            )
            more = api("/plans", graph([fetch, no], "review_first"))
            more = wait(more, lambda x: x["waiting_reason"] == "needs_attention")
            f = next(t for t in more["tasks"] if t["task_key"] == "fetch")
            assert f["last_error"] == "capability_unavailable" and f["attempts"] == 0
        finally:
            api("/connectors/financekb", {"enabled_tools": original}, method="PATCH")
        api("/plans/" + more["id"] + "/tasks/" + f["id"] + "/retry", {})
        more = wait(more, lambda x: x["waiting_reason"] == "completion_unsatisfied")
        supplement = task(
            "comparison",
            "leader",
            "返回补充对照说明：样本已补齐。",
            {"summary": "text"},
            tool_grant={"capabilities": []},
        )
        ok = task(
            "review_again",
            "leader",
            "若 comparison 已提供对照说明，返回 satisfied=true。",
            {"verdict": "json"},
            deps=["fetch", "comparison"],
            input_bindings={"comparison": {"kind": "task_output", "task_key": "comparison", "port": "summary"}},
            tool_grant={"capabilities": []},
        )
        api("/plans/" + more["id"] + "/append-research", {"tasks": [supplement], "evaluator": ok})
        more = wait(more, lambda x: x["status"] in {"succeeded", "failed", "waiting"})
        assert more["status"] == "succeeded" and len(more["tasks"]) == 4 and more["plan_version"] == 2, more[
            "status"
        ]
        print("restored grant, successful retry and supplemental acceptance", more["id"], flush=True)


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
