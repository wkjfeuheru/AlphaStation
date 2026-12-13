"""Output contracts bound to bundle kind.

The contract shape lives in code, not in skill packs, so that a user-imported
bundle inherits the same structure as a built-in one: only its kind matters.
`output schema` enforces the shape at generation time; `validate` re-checks it
before the ports are persisted.
"""

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.delivery import memo

LABEL_HINT = "数字按来源标注 [INPUT]/[CALC]/[MKT]/[EST]；派生数值在 evidence_refs 引用成功回执的 calculation_ref 或已绑定的计算事实。"

MEMO_SCHEMA = {
    "type": "object",
    "description": "研究交付契约：claims 中每条结论必须绑定 evidence_refs，并标明数字来源",
    "properties": {
        "memo_type": {"type": "string", "description": "备忘类型，如 evidence_memo、financial_analysis、macro_memo、industry_memo、domain_memo"},
        "subject": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["ticker", "industry", "macro"]},
                "code": {"type": "string"},
                "as_of": {"type": "string"},
            },
            "required": ["scope", "code", "as_of"],
        },
        "claims": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "topic": {"type": "string", "description": "macro / industry / company / financials / valuation / risk / news / market"},
                    "statement": {"type": "string", "description": LABEL_HINT},
                    "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                },
                "required": ["id", "topic", "statement", "evidence_refs", "confidence"],
            },
        },
        "gaps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"capability": {"type": "string"}, "note": {"type": "string"}},
                "required": ["capability", "note"],
            },
        },
        "posture": {"type": "string", "enum": ["review-ready", "screen-grade", "blocked"]},
        "upstream": {"type": "object", "description": "上游产物引用，如 {fetch: art_xxx#v3}"},
    },
    "required": ["memo_type", "subject", "claims", "gaps", "posture"],
}

VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["pass", "pass_with_notes", "request_revision"]},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "finding_id": {"type": "string"},
                    "aspect": {"type": "string", "enum": ["fact", "logic", "model"]},
                    "target_task_key": {"type": "string"},
                    "target_port": {"type": "string"},
                    "target_section": {"type": "string"},
                    "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                    "suggested_action": {"type": "string"},
                    "reason": {"type": "string"},
                    "evidence_refs": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "finding_id",
                    "aspect",
                    "severity",
                    "suggested_action",
                    "reason",
                    "evidence_refs",
                ],
            },
        },
    },
    "required": ["status", "findings"],
}


def kind_of(binding):
    return (binding or {}).get("kind")


def port_properties(kind, outputs_spec, *, include_verdict=False):
    """Build JSON Schema properties for every declared port, by bundle kind."""
    props = {}
    for port in outputs_spec:
        if kind == "composite" and port == "memo":
            props[port] = MEMO_SCHEMA
        elif port in {"report", "analysis"}:
            props[port] = {"type": "string"}
        elif port in {"facts", "evidence"}:
            props[port] = {"type": "array", "items": {"type": "object"}}
        else:
            props[port] = {"type": "object"}
    if include_verdict:
        props["verdict"] = VERDICT_SCHEMA
    return props


def validate(binding, ports, *, calculation_refs=()):
    """Re-check contracts after generation. Third-party bundles keep shape checks only."""
    if not isinstance(ports, dict):
        return
    kind = kind_of(binding)
    name = (binding or {}).get("name")
    if kind == "composite":
        for value in ports.values():
            if memo.is_memo(value):
                memo.validate(value, bundle=name)
                for claim in value["claims"]:
                    if "[CALC]" in claim["statement"] and any(ch.isdigit() for ch in claim["statement"]):
                        if not set(claim["evidence_refs"]).intersection(calculation_refs):
                            raise DomainError("output_contract_violation", "派生数值须引用成功的授权计算或已绑定的计算事实")
    if kind == "review" and ports.get("verdict") is not None:
        require_verdict(ports["verdict"])


def require_verdict(verdict):
    if not isinstance(verdict, dict):
        raise DomainError("output_contract_violation", "verdict 必须是对象", {"field": "verdict"})
    status = verdict.get("status")
    findings = verdict.get("findings")
    if status not in {"pass", "pass_with_notes", "request_revision"}:
        raise DomainError("output_contract_violation", "verdict.status 取值非法", {"field": "verdict.status"})
    if not isinstance(findings, list) or not all(isinstance(item, dict) for item in findings):
        raise DomainError("output_contract_violation", "verdict.findings 必须是对象数组", {"field": "verdict.findings"})
    severities = {item.get("severity") for item in findings}
    if status == "pass" and findings:
        raise DomainError("output_contract_violation", "pass 不得携带 findings", {"field": "verdict.status"})
    if status == "pass_with_notes" and (not findings or severities - {"low", "medium"}):
        raise DomainError("output_contract_violation", "pass_with_notes 仅允许 low/medium", {"field": "verdict.findings"})
    if status == "request_revision" and not findings:
        raise DomainError("output_contract_violation", "request_revision 必须给出 findings", {"field": "verdict.findings"})
