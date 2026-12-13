from typing import Protocol

class ArtifactBackend(Protocol):
    def read(self, key: str, limit: int) -> bytes: ...

class ArtifactArchive(Protocol):
    def offload(self, context, call, result): ...
