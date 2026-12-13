"""Submit two real Direct questions to an isolated, configured stage-3 workbench."""
import argparse
import json
import time
from urllib.request import Request, urlopen
from uuid import uuid4


QUESTIONS = {
    "fuyao": ("get_a_share_prices_snapshot",
              "请创建 Direct 计划，用 fuyao 的 get_a_share_prices_snapshot 查询贵州茅台"
              "（600519.SH）的最新价格快照，回答 last_price、单位及数据时间。一次取数即可。"),
    "financekb": ("search_research",
                  "请创建 Direct 计划，调用 financekb 的 search_research 检索半导体行业研报，"
                  "page_size=1，给出首条来源的 doc_id、chunk_id 和一句摘录。一次查询即可。"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--source", choices=QUESTIONS, help="exercise only this live connector")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}/api/v1"

    def api(path, payload=None, headers=None):
        req = Request(base + path, data=None if payload is None else json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json", **(headers or {})})
        with urlopen(req, timeout=30) as response:
            return json.load(response)

    workspace = api("/workspaces", {"name": "三阶段联调 " + uuid4().hex[:8]})["id"]
    for source, (tool, prompt) in QUESTIONS.items():
        if args.source and source != args.source:
            continue
        thread = api("/threads", {"workspace_id": workspace, "title": "验收 " + source})["id"]
        path = "/threads/" + thread
        key = uuid4().hex
        turn = api(path + "/messages", {"content": prompt, "client_msg_id": key}, {"Idempotency-Key": key})["turn_id"]
        print(source, workspace, thread, turn, flush=True)
        deadline = time.monotonic() + 360
        while time.monotonic() < deadline:
            messages = api(path + "/messages")["items"]
            answer = next((m for m in messages if m["role"] == "assistant" and m["turn_id"] == turn), None)
            if answer:
                break
            time.sleep(1)
        else:
            raise TimeoutError(turn)
        assert answer["status"] == "succeeded" and answer["data_status"] == "ok", turn
        cited = {c["provenance_id"] for c in answer["citations"]}
        records = api("/provenance?turn_id=" + turn)["items"]
        record = next(r for r in records if r["id"] in cited and r["source"] == source and
                      r["tool"] == f"{source}::{tool}" and r["status"] == "ok" and not r["cache_hit"])
        assert record["as_of"] and record["fetched_at"] and len(record["result_hash"]) == 64
        assert record["plan_id"] and record["task_run_id"] and record["snippet"]
        if source == "financekb":
            assert "doc_id=" in record["locator"] and "chunk_id=" in record["locator"]
        else:
            assert record["pit_quality"] == "snapshot_only"
        print("verified", record["id"], record["plan_id"], record["task_run_id"], record["result_hash"], flush=True)


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
