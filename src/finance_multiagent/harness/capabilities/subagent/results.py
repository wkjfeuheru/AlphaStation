"""Bounded child results and deterministic model-facing views; no persistence I/O."""
from dataclasses import dataclass
from copy import deepcopy
import json
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from finance_multiagent.shared.errors import DomainError


Reference = Annotated[str, Field(min_length=1, max_length=160)]
Missing = Annotated[str, Field(min_length=1, max_length=256)]


class Summary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=1, max_length=2000)
    missing: list[Missing] = Field(default_factory=list, max_length=12)


@dataclass(frozen=True)
class ResultLimits:
    version: str = "subagent-results.v1"
    model_bytes: int = 12 * 1024
    assembled_bytes: int = 64 * 1024
    card_bytes: int = 4 * 1024
    context_bytes: int = 16 * 1024
    max_output_tokens: int = 4096

    def __post_init__(self):
        if any(type(value) is not int or value < 1 for value in (
            self.model_bytes, self.assembled_bytes, self.card_bytes,
            self.context_bytes, self.max_output_tokens)):
            raise ValueError("result limits must be positive integers")


def result_bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")


def check_size(value, limit, *, stage):
    size = len(result_bytes(value))
    if size > limit:
        raise DomainError("subagent_result_limit", "子任务结果超过输出预算",
                          {"stage": stage, "bytes": size, "limit": limit})
    return size


def validate_result(value, schema, limits):
    try:
        if isinstance(value, str):
            # Bound the received JSON as well as its canonical representation.
            if len(value.encode("utf-8")) > limits.model_bytes:
                raise DomainError("subagent_result_limit", "子任务结果超过输出预算",
                                  {"stage": "model", "limit": limits.model_bytes})
            value = json.loads(value)
        check_size(value, limits.model_bytes, stage="model")
        parsed = schema.model_validate(value)
    except (ValueError, TypeError, ValidationError) as exc:
        raise DomainError("subagent_result_invalid", "子任务结果不符合结构化输出契约") from exc
    return parsed.model_copy(update={"missing": list(dict.fromkeys(parsed.missing))})


def validate_assembled(value, limits):
    # Host-added limitations and deterministic checks must also fit. Do not
    # truncate them, reclassify success, or mutate the durable business result.
    size = check_size(value, limits.assembled_bytes, stage="assembled")
    for key in ("provenance_ids", "evidence_ids", "calculation_refs", "artifact_refs"):
        for item in value.get(key, []):
            reference = item.get("artifact_id") if isinstance(item, dict) else item
            if reference is not None and (not isinstance(reference, str) or not 0 < len(reference) <= 160):
                raise DomainError("subagent_result_invalid", "子任务引用字段不符合输出契约")
    return size


def _body(task):
    value = task.get("result") or {}
    value = value.get("result", value) if isinstance(value, dict) else {}
    return value if isinstance(value, dict) else {}


def project_tasks(tasks, references, limits, *, budget=None, changed=()):
    """Keep the complete state index; optional details share one byte budget."""
    budget = min(limits.context_bytes, budget if budget is not None else limits.context_bytes)
    cards = []
    for task in tasks:
        card = {k: deepcopy(task[k]) for k in ("id", "key", "version", "status", "role_id", "depends_on", "dispatched") if k in task}
        if task.get("source_conflicts"):
            card["source_conflict_count"] = len(task["source_conflicts"])
        for key in ("reason", "error"):
            if task.get(key):
                card[key] = str(task[key])[:256]
        if task.get("result") is not None:
            body = _body(task)
            findings = body.get("findings") or []
            checks = body.get("checks") or []
            blockers = sum(item.get("severity") == "blocker" for item in findings if isinstance(item, dict))
            outcomes = [item.get("outcome") for item in checks if isinstance(item, dict)]
            check_status = ("blocked" if blockers or "mismatch" in outcomes else
                            "passed" if outcomes and all(v == "matched" for v in outcomes) else "unverified")
            card["result"] = {"missing_count": len(body.get("missing") or []), "blocker_count": blockers,
                              "check_status": check_status, "detail_omitted": True}
            if task["id"] in references:
                card["result"]["result_ref"] = references[task["id"]]
            if body.get("availability"):
                card["result"]["availability"] = body["availability"]
        cards.append(card)
    used = len(result_bytes(cards))
    if used > budget or any(len(result_bytes(card)) > limits.card_bytes for card in cards):
        raise DomainError("context_overflow", "子任务必要状态超过上下文预算")
    # Keep stable task order; grant detail space to actionable tasks first.
    order = sorted(range(len(cards)), key=lambda i: (
        not (cards[i].get("status") in {"FAILED", "WAITING", "CANCELLED"}
             or cards[i].get("result", {}).get("missing_count")
             or cards[i].get("result", {}).get("blocker_count")),
        cards[i].get("id") not in changed, str(cards[i].get("id", ""))))
    for i in order:
        if "result" not in cards[i] or _body(tasks[i]).get("availability") in {"restricted", "expired"}:
            continue
        body = _body(tasks[i])
        for key, value in (("summary", body.get("summary")), ("missing", body.get("missing"))):
            if not value:
                continue
            candidate = deepcopy(cards[i])
            candidate["result"][key] = value
            size, old = len(result_bytes(candidate)), len(result_bytes(cards[i]))
            if size <= limits.card_bytes and used + size - old <= budget:
                cards[i], used = candidate, used + size - old
    return cards


def changed_tasks(tasks, messages):
    """Use the last planner observation only for display priority, never authority."""
    previous = {}
    for message in messages:
        if message.get("role") != "user" or not isinstance(message.get("content"), str):
            continue
        try:
            value = json.loads(message["content"])
        except ValueError:
            continue
        if isinstance(value, dict) and {"objective", "version", "capabilities", "observations"} <= value.keys():
            observed = value["observations"]
            if isinstance(observed, dict) and isinstance(observed.get("tasks"), list):
                previous = {item["id"]: (item.get("version"), item.get("status"))
                            for item in observed["tasks"] if isinstance(item, dict) and "id" in item}
    return {task["id"] for task in tasks
            if previous.get(task["id"]) != (task.get("version"), task.get("status"))}


def project_history(messages, cards):
    """Project recognized host envelopes on a copy; retain every tool call pair."""
    by_id = {card["id"]: card for card in cards}
    result = deepcopy(messages)
    for message in result:
        raw = message.get("content")
        if not isinstance(raw, str):
            continue
        try:
            value = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if not isinstance(value, dict):
            continue
        if message.get("role") == "user" and {"objective", "version", "capabilities", "observations"} <= value.keys():
            value["observations"] = {"source": "current_host_state"}
        elif message.get("role") == "tool" and {"task_id", "task_version", "result"} <= value.keys():
            card = by_id.get(value["task_id"])
            value["result"] = ({k: v for k, v in card.get("result", {}).items() if k not in {"summary", "missing"}}
                if card and card.get("version") == value["task_version"] else {"detail_omitted": True, "stale": True})
        else:
            continue
        message["content"] = result_bytes(value).decode("utf-8")
    return result
