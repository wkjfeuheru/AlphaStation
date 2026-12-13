"""Bounded artifact retrieval with scope authorization and integrity checks."""
from hashlib import sha256

from finance_multiagent.harness.ports.resources import ArtifactBackend


class ArtifactService:
    def __init__(self, backend: ArtifactBackend, *, authorize, max_bytes=32 * 1024 * 1024):
        self.backend, self.authorize, self.max_bytes = backend, authorize, max_bytes

    def read(self, scope, reference):
        if not self.authorize(scope, reference):
            raise PermissionError("artifact access denied")
        size = reference["size"]
        if not isinstance(size, int) or not 0 <= size <= self.max_bytes:
            raise ValueError("artifact size exceeds retrieval bound")
        raw = self.backend.read(reference["key"], size + 1)
        if len(raw) != size or sha256(raw).hexdigest() != reference["sha256"]:
            raise ValueError("artifact integrity mismatch")
        return raw
