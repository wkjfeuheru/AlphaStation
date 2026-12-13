"""Validated model output. Namespace and publication identifiers are never model input fields."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
from .keys import canonical


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=1000)
    conditions: str = Field(max_length=300)
    source_event_ids: list[str] = Field(min_length=1, max_length=32)
    evidence_status: Literal["observed", "user_provided", "unverified"]
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)


class Experience(Candidate):
    kind: Literal["experience"]
    situation: str = Field(max_length=300)
    action: str = Field(max_length=300)
    outcome: str = Field(max_length=300)


class Preference(Candidate):
    kind: Literal["preference"]
    key: str
    update_requested: bool = False

    @field_validator("key")
    @classmethod
    def normalize(cls, key):
        return canonical(key)


def parse(value):
    if isinstance(value, Candidate):
        return value
    schema = Preference if value.get("kind") == "preference" else Experience
    return schema.model_validate(value)


class Extraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidates: list[Preference | Experience] = Field(max_length=8)
    reason: str = Field(max_length=500)


class Intent(Extraction):
    detected: bool
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    explicit: bool
    ambiguous: bool
    denied: bool
