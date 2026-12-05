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
        assert (
            draft["kind"] == "close_summary" and draft["rule"]["symbol"] == "600519.SH"
        ), draft
        path = "/automations/" + draft["id"]
        market_tool = "fuyao::get_a_share_prices_historical"
        if draft["rule"].get("tool") != market_tool:
            draft = request(
                "PATCH",
                path,
                headers={"If-Match": str(draft["version"])},
                json={"rule": {**draft["rule"], "tool": market_tool}},
            )
        enabled = request(
            "POST", path + "/resume", headers={"If-Match": str(draft["version"])}
        )
        try:
            job = request(
                "POST", path + "/run", headers={"Idempotency-Key": str(uuid4())}
            )
            run = settled(lambda: request("GET", path + "/runs/" + job["id"]))
            result = run["result"]
            assert (
                result["body"]
                and result["sources"]
                and result["sources"][0]["tool"] == market_tool
            ), result
            href = f"#/automations/{draft['id']}?run={job['id']}"
            for _ in range(15):
                notices = request("GET", "/notifications")["items"]
                if sum(n["href"] == href for n in notices) == 1:
                    break
                sleep(1)
            else:
                raise AssertionError("收盘总结通知未送达")
            print(ws, thread, sent["turn_id"], href, result, flush=True)
        finally:
            request(
                "POST", path + "/pause", headers={"If-Match": str(enabled["version"])}
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int)
    main(parser.parse_args().port)
