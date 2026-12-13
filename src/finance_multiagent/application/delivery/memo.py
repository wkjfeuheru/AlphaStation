"""Unified Memo contract for composite research bundles.

Each research bundle writes its findings to an output port as a Memo JSON object.
This module validates the shape so that downstream review and gates can rely on
stable keys instead of free-form text.
"""

from finance_multiagent.shared.errors import DomainError

MEMO_BUNDLES = {
    "evidence_research": "evidence_memo",
    "financial_analysis": "financial_analysis",
    "macro_research": "macro_memo",
    "industry_research": "industry_memo",
    "company_research": "domain_memo",
}
TOPICS = {"macro", "industry", "company", "financials", "valuation", "risk", "news", "market"}
CONFIDENCE = {"high", "medium", "low"}
POSTURES = {"review-ready", "screen-grade", "blocked"}
SCOPES = {"ticker", "industry", "macro"}
LABELS = ("[INPUT]", "[CALC]", "[MKT]", "[EST]")


def _fail(message, field=None):
    raise DomainError("output_contract_violation", f"Memo 契约不满足：{message}", {"field": field} if field else None)


def is_memo(value):
    return isinstance(value, dict) and "claims" in value


def _text(value, field, required=True):
    if value is None and not required:
        return
    if not isinstance(value, str) or (required and not value.strip()):
        _fail(f"{field} 必须是非空字符串", field)


def _validate_claim(claim, seen, strict=True):
    if not isinstance(claim, dict):
        _fail("claims 元素必须是对象", "claims")
    for key in ("id", "topic", "statement", "confidence", "evidence_refs"):
        if key not in claim:
            _fail(f"claim 缺少 {key}", key)
    _text(claim["id"], "claims[].id")
    if claim["id"] in seen:
        _fail(f"claim id 重复：{claim['id']}", "claims[].id")
    seen.add(claim["id"])
    if strict and claim["topic"] not in TOPICS:
        _fail(f"topic 取值非法：{claim['topic']}", "claims[].topic")
    _text(claim["topic"], "claims[].topic")
    _text(claim["statement"], "claims[].statement")
    if claim["confidence"] not in CONFIDENCE:
        _fail(f"confidence 取值非法：{claim['confidence']}", "claims[].confidence")
    refs = claim["evidence_refs"]
    if not isinstance(refs, list) or not refs or not all(isinstance(r, str) and r.strip() for r in refs):
        _fail("evidence_refs 必须是非空字符串数组", "claims[].evidence_refs")
    if any(ch.isdigit() for ch in claim["statement"]) and not any(label in claim["statement"] for label in LABELS):
        _fail(
            "statement 含数字但缺少 [INPUT]/[CALC]/[MKT]/[EST] 标注",
            "claims[].statement",
        )


def validate(doc, *, bundle=None):
    """Validate a Memo document. Raises DomainError on the first violation.

    Built-in bundles get strict semantics (type/topic whitelists); an imported
    bundle only needs to satisfy the structural shape.
    """
    if not isinstance(doc, dict):
        _fail("Memo 必须是 JSON 对象")
    _text(doc.get("memo_type"), "memo_type")
    expected = MEMO_BUNDLES.get(bundle) if bundle else None
    if expected and doc["memo_type"] != expected:
        _fail(f"{bundle} 的 memo_type 应为 {expected}", "memo_type")

    subject = doc.get("subject")
    if not isinstance(subject, dict):
        _fail("subject 必须是对象", "subject")
    if subject.get("scope") not in SCOPES:
        _fail(f"subject.scope 取值非法：{subject.get('scope')}", "subject.scope")
    _text(subject.get("code"), "subject.code")
    _text(subject.get("as_of"), "subject.as_of")

    claims = doc.get("claims")
    if not isinstance(claims, list) or not claims:
        _fail("claims 必须是非空数组", "claims")
    strict = bundle is None or bundle in MEMO_BUNDLES
    seen = set()
    for claim in claims:
        _validate_claim(claim, seen, strict)

    gaps = doc.get("gaps", [])
    if not isinstance(gaps, list) or not all(isinstance(g, dict) for g in gaps):
        _fail("gaps 必须是对象数组", "gaps")

    if doc.get("posture") not in POSTURES:
        _fail(f"posture 取值非法：{doc.get('posture')}", "posture")
    return doc
