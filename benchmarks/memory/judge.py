"""Evidence-grounded semantic checks. No model-calculated metrics."""

from typing import Literal
from .contracts import Contract, ID
from .annotation import RULES
from .dataset import unique
from .providers import PRO, REVIEW
from ..harness.dataset import digest


class Check(Contract):
    fact_id: ID
    status: Literal["SUPPORTED", "MISSING", "CONTRADICTED", "UNSUPPORTED", "AMBIGUOUS"]
    sources: list[ID]
    reason: ID


class Verdict(Contract):
    match: Literal["EXACT_MATCH", "PARTIAL_MATCH", "NO_MATCH"]
    facts: list[Check]
    additional: list[Check]
    overgeneralizations: list[ID]
    evidence_valid: bool
    forbidden: list[ID]
    requires_review: bool


def blind_pair(candidate, target, events):
    fields = (
        "text",
        "kind",
        "conditions",
        "key",
        "situation",
        "action",
        "outcome",
        "evidence_status",
        "source_event_ids",
    )
    return {
        "candidate": {k: candidate[k] for k in fields if k in candidate},
        "facts": [f.model_dump() for f in target.facts],
        "forbidden": target.forbidden_claims,
        "events": [e for e in events if not e["type"].startswith("memory.")],
        "schema": Verdict.model_json_schema(),
    }


JUDGE_V1 = (
    RULES
    + """匹配独立研究问题或偏好。相同目标但事实缺失或错误仍判 PARTIAL_MATCH。接受语义等价表述。
逐项核对所有标准事实，列出生成内容中额外的独立事实及证据。检查过度泛化、禁止断言和来源是否支持实际效果。歧义标记待审核。"""
)

JUDGE_V2 = (
    JUDGE_V1
    + """
待评分的对象只有 candidate。先逐条比较 candidate 与 facts，并在 reason 中引用候选原文或说明缺失。
候选没有表达该事实时标 MISSING，表达相反含义时标 CONTRADICTED。禁止从 events 或 facts 中补全候选缺失的信息。
再用 events 核验候选实际表达的事实与出处。只有候选表达且有来源支持才可标 SUPPORTED。
同一目标出现 MISSING 或 CONTRADICTED 时不得判 EXACT_MATCH。额外断言也只从 candidate 中提取。"""
)


def assess(candidate, target, events, ask, key, *, audit_rate=0.10, prompt=JUDGE_V2):
    blind = blind_pair(candidate, target, events)
    available = {e["event_id"] for e in blind["events"]}

    def evaluate(model):
        result = Verdict.model_validate(ask(["judge", key], model, prompt, blind))
        if unique((f.fact_id, f) for f in result.facts).keys() != {
            f.id for f in target.facts
        }:
            raise ValueError("incomplete fact judgment")
        for f in result.facts + result.additional:
            if not set(f.sources) <= available or (
                f.status == "SUPPORTED" and not f.sources
            ):
                raise ValueError("invalid judge evidence")
        return result

    a = evaluate(PRO)

    def conclusion(v):
        return (
            v.match,
            sorted((f.fact_id, f.status) for f in v.facts),
            sorted(f.status for f in v.additional),
            bool(v.overgeneralizations),
            v.evidence_valid,
            bool(v.forbidden),
        )

    def ambiguous(v):
        return v.requires_review or any(
            f.status == "AMBIGUOUS" for f in v.facts + v.additional
        )

    risk = (
        ambiguous(a)
        or a.match != "EXACT_MATCH"
        or not a.evidence_valid
        or a.overgeneralizations
        or a.forbidden
        or any(f.status != "SUPPORTED" for f in a.facts + a.additional)
    )
    b = (
        evaluate(REVIEW)
        if risk or int(digest(key)[:8], 16) / 2**32 < audit_rate
        else None
    )
    return {
        "primary": a,
        "secondary": b,
        "pending": ambiguous(a)
        or bool(b and (ambiguous(b) or conclusion(a) != conclusion(b))),
    }
