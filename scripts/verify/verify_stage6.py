"""Exercise release operations against an isolated deployment. --capacity submits ten live conversational turns."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
from time import monotonic, sleep
from uuid import uuid4
import httpx


def p95(values):
    return round(sorted(values)[math.ceil(0.95 * len(values)) - 1], 2)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--port", type=int, required=True)
    args.add_argument("--capacity", action="store_true")
    options = args.parse_args()
    base = f"http://127.0.0.1:{options.port}/api/v1"
    with httpx.Client(base_url=base, timeout=40, trust_env=False) as client:
        suffix = uuid4().hex[:10]

        def post(path, body):
            res = client.post(path, json=body)
            res.raise_for_status()
            return res.json()

        ws = post("/workspaces", {"name": "发布验收-" + suffix})
        workspace = ws["id"]
        thread = post("/threads", {"workspace_id": workspace, "title": "线程-" + suffix})
        payload = ("stage6-" + suffix).encode()
        f = client.post(
            "/files", data={"workspace_id": workspace}, files={"file": (suffix + ".txt", payload, "text/plain")}
        )
        f.raise_for_status()
        file_id = f.json()["id"]
        assert client.get("/files/" + file_id + "/content").content == payload
        hits = client.get("/search", params={"q": suffix, "workspace_id": workspace}).json()["items"]
        assert {i["id"] for i in hits} >= {workspace, file_id, thread["id"]}
        assert not client.get("/search", params={"q": "xxxyyynotfound", "workspace_id": workspace}).json()[
            "items"
        ]
        patch = client.patch(
            "/workspaces/" + workspace,
            headers={"If-Match": str(ws["version"])},
            json={"turn_warn_cny": "2.5", "turn_limit_cny": "12"},
        )
        patch.raise_for_status()
        assert float(client.get("/workspaces/" + workspace).json()["turn_limit_cny"]) == 12
        for k in ("etl", "factor", "backtest"):
            r = client.post("/jobs", json={"kind": k, "workspace_id": workspace, "spec": {}})
            assert r.status_code == 501 and r.json()["error"]["code"] == "not_implemented"
        assert client.get("/jobs", params={"workspace_id": workspace}).json()["items"] == []
        draft = post("/automations", {"workspace_id": workspace, "name": "晨报-"+suffix, "instructions": "汇总市场动态",
                                      "schedule_type": "weekdays", "schedule_config": {"time":"08:30"}, "status": "draft"})
        catalog = client.get("/automations", params={"workspace_id": workspace, "q": suffix}).json()
        assert [a["id"] for a in catalog["items"]] == [draft["id"]] and draft["next_run_at"] is None
        deleted = client.delete("/automations/"+draft["id"], headers={"If-Match": str(draft["version"])})
        assert deleted.status_code == 204 and client.get("/automations/"+draft["id"]).status_code == 404
        assert client.get("/cost", params={"workspace_id": workspace}).json()["total"]["model_calls"] == 0
        print("PASS search, file, budgets, costs, automation drafts and disabled quantitative jobs", workspace, file_id, flush=True)
        if not options.capacity:
            return
        threads = [post("/threads", {"workspace_id": workspace, "title": "并发验收"})["id"] for _ in range(9)]

        def send(tid):
            start = monotonic()
            res = client.post(
                "/threads/" + tid + "/messages",
                json={"content": "请用一句中文说明何谓复利，无需外部取数。", "client_msg_id": uuid4().hex},
            )
            return res, (monotonic() - start) * 1000

        with ThreadPoolExecutor(8) as pool:
            replies = list(pool.map(send, threads[:8]))
        assert all(r.status_code == 202 for r, _ in replies), [r.status_code for r, _ in replies]
        replies += [send(threads[0]), send(threads[8])]
        assert all(res.status_code == 202 for res, _ in replies)
        expected = {res.json()["turn_id"] for res, _ in replies}
        terminal = {}
        peak = 0
        deadline = monotonic() + 360
        while expected - terminal.keys() and monotonic() < deadline:
            running = 0
            for tid in threads:
                states = client.get("/threads/" + tid + "/turns").json()["items"]
                active = [turn for turn in states if turn["status"] == "running"]
                assert len(active) <= 1, (tid, active)
                running += len(active)
                terminal.update({turn["id"]: turn["status"] for turn in states
                                 if turn["status"] not in ("queued", "running")})
            peak = max(peak, running)
            if expected - terminal.keys():
                sleep(0.3)
        assert terminal.keys() == expected and all(v == "succeeded" for v in terminal.values()), terminal
        print(json.dumps({"accepted": len(expected), "peak_observed_running": peak,
                          "admission_p95_ms": p95([ms for _, ms in replies]), "terminal": terminal}))


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
