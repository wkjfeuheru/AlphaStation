"""External data is validated before it reaches a model or a scorer."""

from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

ID = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]
Kind = Literal["preference", "experience"]
Decision = Literal["SHOULD_WRITE", "SHOULD_CONFIRM", "SHOULD_SKIP"]
Operation = Literal["CREATE", "UPDATE", "DUPLICATE", "MERGE", "CONFLICT", "SKIP"]
Score = Annotated[float, Field(ge=0, le=1)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class Caps(Contract):
    pilot: float = Field(gt=0, le=10)
    total: float = Field(gt=0, le=200)


class Spec(Contract):
    version: Literal["v1"]
    seed: int
    caps: Caps
    rates: dict[ID, list[float]]
    thresholds: list[Score]
    ks: list[int]
    batch_size: int = Field(ge=1, le=20)

    @model_validator(mode="after")
    def check(self):
        if (
            self.caps.pilot > self.caps.total
            or self.ks != [1, 3, 5, 8]
            or 0.9 not in self.thresholds
        ):
            raise ValueError("invalid caps, K or missing baseline")
        if set(self.rates) != {
            "deepseek-flash",
            "deepseek-v4-pro",
            "glm-5.4",
            "qwen3.7-plus",
            "text-embedding-v4",
        }:
            raise ValueError("missing or unknown model")
        for model, pair in self.rates.items():
            if (
                len(pair) != 2
                or pair[0] <= 0
                or pair[1] < 0
                or (pair[1] == 0) != (model == "text-embedding-v4")
            ):
                raise ValueError("invalid rate")
        return self


class Case(Contract):
    case_id: ID
    group_id: ID
    split: Literal["dev", "test"]
    task_type: Literal["write", "recall", "reuse"]
    scenario: ID
    provenance: Literal["controlled", "manual", "adversarial", "history"]
    workspace_ref: ID
    actor_ref: ID
    as_of: ID
    snapshot_id: ID
    input_ref: ID
    path: Literal["W1", "W2", "W3", "W4"] | None = None
    trigger_event_id: ID | None = None
    initial_state_ref: ID | None = None
    primary: Decision | None = None
    tags: list[ID] = []

    @model_validator(mode="after")
    def validate_case(self):
        from datetime import datetime

        if datetime.fromisoformat(self.as_of).tzinfo is None:
            raise ValueError("as_of must include timezone")
        if self.task_type == "write" and not all(
            [self.path, self.trigger_event_id, self.initial_state_ref, self.primary]
        ):
            raise ValueError("missing write case metadata")
        return self


class Fact(Contract):
    id: ID
    field: ID
    critical: bool
    claim: ID
    sources: list[ID] = Field(min_length=1)


class Target(Contract):
    gold_id: ID
    kind: Kind
    decision: Decision
    operation: Operation
    requires_confirmation: bool
    source_event_ids: list[ID] = Field(min_length=1)
    evidence_status: Literal["observed", "user_provided", "unverified"]
    facts: list[Fact] = Field(min_length=1)
    forbidden_claims: list[str]
    key: ID | None = None
    value: dict | None = None
    target_id: ID | None = None
    revision: int | None = Field(default=None, ge=1)
    approval: Literal["accept", "reject", "expire"] | None = None

    @model_validator(mode="after")
    def check_target(self):
        if self.decision == "SHOULD_SKIP" or (
            self.decision == "SHOULD_CONFIRM" and not self.requires_confirmation
        ):
            raise ValueError("use negative_targets for SKIP or mark confirmation")
        if self.operation in ("UPDATE", "MERGE", "CONFLICT") and not (
            self.target_id and self.revision
        ):
            raise ValueError("missing target version")
        if self.kind == "preference" and (not self.key or self.value is None):
            raise ValueError("missing preference key/value")
        if len({f.id for f in self.facts}) != len(self.facts) or any(
            not set(f.sources) <= set(self.source_event_ids) for f in self.facts
        ):
            raise ValueError("fact id or provenance mismatch")
        return self


class Negative(Contract):
    content: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class WriteGold(Contract):
    case_id: ID
    targets: list[Target]
    negative_targets: list[Negative]

    @model_validator(mode="after")
    def check(self):
        if (
            not self.targets
            and not self.negative_targets
            or len({x.gold_id for x in self.targets}) != len(self.targets)
        ):
            raise ValueError("missing gold or duplicate target")
        return self


class Memory(Contract):
    memory_id: ID
    revision: int = Field(ge=1)
    namespace: ID
    kind: Kind
    key: ID | None = None
    value: dict
    source_ref: ID
    visibility_ref: ID
    category: ID

    @model_validator(mode="after")
    def check(self):
        required = ["text", "conditions"]
        if self.kind == "preference":
            from finance_multiagent.harness.capabilities.memory.keys import canonical

            if not self.key or canonical(self.key) != self.key:
                raise ValueError("canonical preference key required")
        else:
            required += ["situation", "action", "outcome"]
        if (
            any(not isinstance(self.value.get(k), str) for k in required)
            or not self.value["text"].strip()
        ):
            raise ValueError("invalid memory content")
        return self


class Query(Contract):
    query_id: ID
    case_id: ID
    query: str = Field(min_length=1)
    corpus_version: ID
    kind: Kind
    expected_loaded: list[ID] = []
    expected_applied: list[ID] = []
    expected_excluded: list[ID] = []
    overridden: list[ID] = []


class Qrel(Contract):
    query_id: ID
    memory_id: ID
    revision: int = Field(ge=1)
    relevance: int = Field(ge=0, le=3)
    validity: Literal[
        "VALID",
        "EXPIRED",
        "DELETED",
        "SUPERSEDED",
        "UNAUTHORIZED",
        "SOURCE_REVOKED",
        "PENDING",
    ]
    harmful_if_applied: bool
    reason: ID


class Pair(Contract):
    pair_id: ID
    case_id: ID
    source_task_ref: ID
    followup_task_ref: ID
    modes: list[Literal["direct", "ptc"]] = Field(min_length=1, max_length=2)
    target_ids: list[ID]
    oracle_ref: ID
    success_checks: list[ID] = Field(min_length=1)
    recurrence_checks: list[ID]
    evidence_rules: list[ID] = Field(min_length=1)
