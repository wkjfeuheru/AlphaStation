"""Exercise uploads and restore checks through an isolated Web endpoint."""

import argparse
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--restored", action="store_true")
    args = parser.parse_args()
    payload = b"attachment fixture\n" * 125_000
    content_hash = hashlib.sha256(payload).hexdigest()
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}/api/v1", timeout=20, trust_env=False) as client:
        if args.restored:
            receipt = json.loads(args.receipt.read_text(encoding="utf8"))
            assert client.get("/files/" + receipt["id"] + "/content").content == payload
            item = client.get("/files/" + receipt["id"]).raise_for_status().json()
            assert item["sha256"] == content_hash and item["removed_at"]
            print("PASS B10 restore of removed bound attachment, by original ID and hash")
            return

        ws = client.post("/workspaces", json={"name": "附件验收-" + uuid4().hex,
                                            "root_path": "/mnt/bind"}).raise_for_status().json()

        def upload():
            return client.post("/files", data={"workspace_id": ws["id"]},
                               files={"file": ("中文年报.txt", payload, "text/plain")})

        item = upload().raise_for_status().json()
        assert item["sha256"] == content_hash
        download = client.get("/files/" + item["id"] + "/content").raise_for_status()
        assert download.content == payload and "filename*=UTF-8''" in download.headers["content-disposition"]
        duplicate = upload()
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "conflict"
        client.delete("/files/" + item["id"], headers={"X-Confirm-Delete": "true"}).raise_for_status()
        assert client.get("/files/" + item["id"] + "/content").content == payload
        args.receipt.write_text(json.dumps(item, ensure_ascii=False), encoding="utf8")
        print("PASS B12 B13 B14 upload beyond 1 MiB, Unicode download and duplicate path")


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
