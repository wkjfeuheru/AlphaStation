"""HTTP-independent metadata passed to application commands."""
from dataclasses import dataclass


@dataclass(frozen=True)
class RequestMetadata:
    request_id: str
    path: str = ""
