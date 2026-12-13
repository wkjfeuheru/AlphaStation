"""Versioned memory publication data; contains no clients or ORM identities."""
from dataclasses import dataclass
from uuid import UUID
from typing import Protocol

@dataclass(frozen=True)
class Publication:
    id: UUID
    logical_id: UUID
    workspace_id: UUID
    actor_id: UUID
    expected_revision: int
    attempts: int
    payload: dict
    payload_hash: str
    source_event_id: UUID

class PublicationStore(Protocol):
    def preflight(self, job: Publication): ...
    def publish_head(self, job: Publication, version: int, point: UUID, collection: str): ...
