"""Measure first visible answer from actual SSE streams in a dedicated local test deployment."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
from threading import Event
from time import monotonic, sleep
from uuid import uuid4
import httpx


def run(port, n):
    with httpx.Client(base_url=f"http://127.0.0.1:{port}/api/v1", trust_env=False, timeout=150) as client:
        def create(path, payload):
            response = client.post(path, json=payload)
            response.raise_for_status()
            return response.json()
        ws = create("/workspaces", {"name": "首字延迟 " + uuid4().hex[:10]})["id"]
        for expected, prompt in [(0, "无需使用任何工具。请用一句话解释复利。"),
                                 (1, "请实际查询 fuyao 的 get_a_share_prices_snapshot，参数 thscodes=600519.SH，只调用一次行情快照，回答其最新可用价格及日期。")]:
            samples = []
            for _ in range(n):
                tid = create("/threads", {"workspace_id": ws, "title": "首字延迟"})["id"]
                ready = Event()
                def watch():
                    first = None
                    count = 0
                    with client.stream("GET", "/threads/" + tid + "/events") as response:
                        response.raise_for_status()
                        ready.set()
                        for line in response.iter_lines():
                            if line.startswith("event: "):
                                event = line[7:]
                                if event == "agent.token" and first is None:
                                    first = monotonic()
                                if event == "tool.result":
                                    count += 1
                                if event in {"turn.succeeded", "turn.failed", "turn.cancelled", "turn.completed"}:
                                    return first, count, event
                with ThreadPoolExecutor(1) as pool:
                    future = pool.submit(watch)
                    if not ready.wait(6):
                        raise RuntimeError("SSE did not connect")
                    sleep(0.15)
                    start = monotonic()
                    create("/threads/" + tid + "/messages", {"client_msg_id": uuid4().hex,"content": prompt})
                    first, count, terminal = future.result(timeout=145)
                ms = round((first-start)*1000, 2) if first is not None else None
                print(json.dumps({"thread": tid, "expected_tools": expected,"tool_results": count,
                                  "first_ms": ms,"terminal":terminal}), flush=True)
                if ms is not None and count == expected and terminal in {"turn.succeeded", "turn.completed"}:
                    samples.append(ms)
            if samples:
                print(json.dumps({"tools":expected, "n":len(samples),
                                  "first_token_p95_ms":sorted(samples)[math.ceil(.95*len(samples))-1]}),flush=True)


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", required=True, type=int)
    ap.add_argument("--n", default=5, type=int)
    args = ap.parse_args()
    run(args.port, args.n)
