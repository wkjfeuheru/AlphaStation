"""Isolated shell lifecycle with injected broker and archive codec."""
import base64
import hashlib
import time
from finance_multiagent.shared.errors import DomainError


class ShellRuntime:
    def __init__(self, broker, pack, unpack):
        self.broker, self.pack, self.unpack = broker, pack, unpack

    def run(self, identity, program, before, *, check, materials=None):
        image = self.broker.images().get("bash")
        if not image:
            raise DomainError("sandbox_unavailable", "Bash 沙箱镜像未就绪")
        archive = self.pack(before)
        files = {"workspace.tar": base64.b64encode(archive).decode()}
        refs = {}
        for index, (ref, raw) in enumerate((materials or {}).items()):
            name = f"material-{index}"
            files[name] = base64.b64encode(raw).decode()
            refs[ref] = name
        fingerprint = "sha256:" + hashlib.sha256((image + program.model_dump_json()).encode() + archive + b"".join(
            ref.encode() + hashlib.sha256(raw).digest() for ref, raw in sorted((materials or {}).items()))).hexdigest()
        deadline = time.time() + min(300, program.timeout + 3)
        payload = {"language": "bash", "image": image, "fingerprint": fingerprint,
                   "deadline": deadline, "code": program.command, "inputs": {"cwd": program.cwd,
                   "timeout": min(program.timeout, 297)}, "materials": refs, "files": files,
                   "outputs": ["workspace.tar"], "contracts": {}}
        try:
            check()
            current = self.broker.inspect(identity)
            if current is None:
                queue_deadline = time.monotonic() + 300
                while True:
                    check()
                    deadline = time.time() + min(300, program.timeout + 3)
                    payload["deadline"] = deadline
                    try:
                        self.broker.request("POST", f"executions/{identity}", payload=payload)
                        break
                    except DomainError as exc:
                        if exc.code != "sandbox_capacity" or time.monotonic() >= queue_deadline:
                            raise
                        time.sleep(.2)
            while True:
                check()
                current = self.broker.inspect(identity)
                if current and current["status"] == "exited":
                    if current.get("error"):
                        raise DomainError(current["error"], "Bash 沙箱未完成执行，未回写文件")
                    raw = self.broker.request("GET", f"executions/{identity}/files/workspace.tar", binary=True)
                    expected = current["files"]["workspace.tar"]
                    if len(raw) != expected["bytes"] or hashlib.sha256(raw).hexdigest() != expected["sha256"]:
                        raise DomainError("input_fingerprint_mismatch", "沙箱工作区输出校验失败")
                    return {**current["result"], "image_id": image, "input_fingerprint": fingerprint}, self.unpack(raw)
                if time.time() > deadline + 5:
                    raise DomainError("sandbox_timeout", "Bash 执行超时")
                time.sleep(.15)
        except BaseException:
            # Failure to confirm termination is deliberately propagated. The call
            # stays pending and the next workspace writer must reconcile it first.
            self.broker.stop(identity)
            raise


    def reconcile(self, identity):
        state = self.broker.inspect(identity)
        if state and state["status"] != "exited":
            self.broker.stop(identity)
            state = self.broker.inspect(identity)
        if state and state["status"] != "exited":
            raise DomainError("sandbox_stop_unconfirmed", "尚未确认沙箱进程终止，工作区写权限保留")
        return state
