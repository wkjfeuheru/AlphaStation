"""Shared sandbox lifecycle; provider I/O belongs to the injected backend."""
from finance_multiagent.harness.ports.sandbox import SandboxBackend


class SandboxManager:
    def __init__(self, backend: SandboxBackend):
        self.backend = backend

    def images(self):
        images = self.backend.images()
        if not isinstance(images, dict) or any(not isinstance(v, str) or not v for v in images.values()):
            raise ValueError("invalid sandbox image manifest")
        return dict(images)

    def request(self, method, resource, *, payload=None, missing=False, binary=False):
        return self.backend.request(method, resource, payload=payload, missing=missing, binary=binary)

    def inspect(self, identity):
        return self.request("GET", f"executions/{identity}", missing=True)

    def stop(self, identity):
        return self.request("POST", f"executions/{identity}/stop", missing=True)

    def release(self, identity):
        return self.request("DELETE", f"executions/{identity}", missing=True)

    def cleanup(self, identity):
        result = self.stop(identity)
        if result is not None and result.get("status") != "exited":
            raise RuntimeError("sandbox stop is not confirmed")
        return self.release(identity)

    def close(self):
        self.backend.close()
