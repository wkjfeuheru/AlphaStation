"""Verify cookie authentication and role boundaries on a freshly restored localhost QA deployment."""

import argparse
import os
import secrets
import subprocess
from uuid import uuid4

import httpx


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", required=True)
    ap.add_argument("--port", required=True, type=int)
    ap.add_argument("--restored-file", required=True)
    ap.add_argument("--restored-sha256", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--draft", required=True)
    args = ap.parse_args()
    if not args.project.startswith("fma-stage6-dr"):
        ap.error("use a dedicated restored QA project")
    mail = "qa-admin@stage6.local"
    password = os.getenv("FMA_QA_ADMIN_PASSWORD") or secrets.token_urlsafe(28)
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            args.project,
            "exec",
            "-T",
            "api",
            "python",
            "-m",
            "finance_multiagent.composition.commands",
            mail,
        ],
        input=password + "\n",
        text=True,
        capture_output=True,
    )
    if result.returncode and not os.getenv("FMA_QA_ADMIN_PASSWORD"):
        raise RuntimeError(
            "use a fresh QA restore or provide the existing QA administrator password in the environment"
        )
    base = f"http://127.0.0.1:{args.port}/api/v1"
    with (
        httpx.Client(base_url=base, trust_env=False) as admin,
        httpx.Client(base_url=base, trust_env=False) as member,
    ):
        assert admin.get("/auth/me").status_code == 401
        r = admin.post("/auth/login", json={"email": mail, "password": password})
        r.raise_for_status()
        assert "HttpOnly" in r.headers["set-cookie"] and "samesite=lax" in r.headers["set-cookie"].lower()
        assert admin.get("/auth/me").json()["user"]["role"] == "admin"
        assert admin.post("/workspaces", json={"name": "csrf检查"}).status_code == 403
        admin.headers["X-CSRF-Token"] = r.json()["csrf_token"]
        plan = admin.get("/plans/" + args.plan)
        assert plan.status_code == 200 and plan.json()["status"] == "succeeded"
        draft = admin.get("/artifacts/" + args.draft).json()
        assert draft["exportable"]
        import hashlib

        for ref in draft["final_artifacts"].values():
            f = admin.get("/artifacts/" + ref["artifact_id"] + "/content", params={"download": 1})
            assert (
                f.status_code == 200
                and "sha256:" + hashlib.sha256(f.content).hexdigest() == ref["content_hash"]
            )
        restored = admin.get("/files/" + args.restored_file + "/content")
        assert (
            restored.status_code == 200 and hashlib.sha256(restored.content).hexdigest() == args.restored_sha256
        )
        email = uuid4().hex + "@stage6.local"
        secret = secrets.token_urlsafe(24)
        user = admin.post(
            "/members", json={"email": email, "password": secret, "role": "member", "display_name": "权限验收"}
        )
        user.raise_for_status()
        who = member.post("/auth/login", json={"email": email, "password": secret})
        who.raise_for_status()
        member.headers["X-CSRF-Token"] = who.json()["csrf_token"]
        assert member.get("/plans/" + args.plan).status_code == 404
        assert member.get("/audit-logs").status_code == 403
        assert member.get("/files/" + args.restored_file + "/content").status_code == 404
        assert member.get("/cost").json()["total"]["model_calls"] == 0
        assert not member.get("/search", params={"q": "发布验收"}).json()["items"]
        assert member.post("/workspaces", json={"name": email}).status_code == 201
        assert admin.patch("/members/" + user.json()["id"], json={"status": "disabled"}).status_code == 200
        assert member.get("/auth/me").status_code == 401
        assert admin.post("/auth/logout").status_code == 204 and admin.get("/auth/me").status_code == 401
    print(
        "PASS restored plan, frozen report hashes, uploaded file, sessions, CSRF, authorization, revocation and logout"
    )


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
