"""Exercise a real chat-created closing summary on an isolated deployment after market close."""

import argparse
from time import monotonic, sleep
from uuid import uuid4

import httpx


def settled(fetch, timeout=180):
    end = monotonic() + timeout
    while monotonic() < end:
        value = fetch()
        if value["status"] in {"succeeded", "failed", "cancelled"}:
            assert value["status"] == "succeeded", value.get("error")
            return value
        sleep(1)
    raise TimeoutError("运行超时")


def main(port):
    with httpx.Client(
        base_url=f"http://127.0.0.1:{port}/api/v1", trust_env=False, timeout=40
    ) as client:

        def request(method, path, **kwargs):
            response = client.request(method, path, **kwargs)
            response.raise_for_status()
            return response.json()

        ws = request(
            "POST", "/workspaces", json={"name": "P1 实盘收盘验收 " + uuid4().hex[:8]}
        )["id"]
        thread = request("POST", "/threads", json={"workspace_id": ws})["id"]
        sent = request(
            "POST",
            f"/threads/{thread}/messages",
            json={
                "content": "请为我创建一个定时任务草稿，每个工作日北京时间 15:15 推送贵州茅台（600519.SH）收盘总结，用一句话说明收盘价。发到我的站内通知。我会打开草稿确认启用。",
                "client_msg_id": str(uuid4()),
            },
        )
        settled(
            lambda: next(
                t
                for t in request("GET", f"/threads/{thread}/turns")["items"]
                if t["id"] == sent["turn_id"]
            )
        )
        drafts = request("GET", "/automations", params={"workspace_id": ws})["items"]
        assert len(drafts) == 1 and drafts[0]["status"] == "draft", drafts
        draft = drafts[0]
        assert draft["schedule_type"] == "weekdays" and draft["schedule_config"]["time"] == "15:15"
        assert "600519" in draft["instructions"] or "贵州茅台" in draft["instructions"]
        path = "/automations/" + draft["id"]
        enabled = request(
            "POST", path + "/resume", headers={"If-Match": str(draft["version"])}
        )
        try:
            job = request(
                "POST", path + "/run", headers={"Idempotency-Key": str(uuid4())}
            )
            run = settled(lambda: request("GET", path + "/runs/" + job["id"]))
            assert run["thread_id"] != thread and run["turn_id"]
            messages = request("GET", f"/threads/{run['thread_id']}/messages")["items"]
            assert any(m.get("content") == draft["instructions"] for m in messages)
            href = f"#/workspace/{ws}?thread={run['thread_id']}"
            for _ in range(15):
                notices = request("GET", "/notifications")["items"]
                if sum(n["href"] == href for n in notices) == 1:
                    break
                sleep(1)
            else:
                raise AssertionError("收盘总结通知未送达")
            print(ws, thread, sent["turn_id"], href, run["status"], flush=True)
        finally:
            request(
                "POST", path + "/pause", headers={"If-Match": str(enabled["version"])}
            )


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int)
    main(parser.parse_args().port)
