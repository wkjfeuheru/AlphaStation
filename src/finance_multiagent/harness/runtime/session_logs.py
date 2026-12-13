"""Portable execution transcript values. No filesystem clients enter Agent State."""
import json
import re

_PRIVATE = {"reasoning_content", "chain_of_thought", "reasoning"}
_SECRET = re.compile(r"(?i)^(?:api[_-]?key|password|secret|access_token|authorization|cookie)$")
_VALUE = re.compile(r"(?i)(?:authorization\s*:\s*(?:bearer\s+)?\S+|\bsk-[A-Za-z0-9_.-]{8,}|(?:api[_-]?key|password|secret|token)\s*[:=]\s*[^\s,;]+)")


def sanitize(value):
    if isinstance(value, dict):
        return {str(k): "[REDACTED]" if _SECRET.fullmatch(str(k)) else sanitize(v)
                for k, v in value.items() if str(k).lower() not in _PRIVATE}
    if isinstance(value, (tuple, list)):
        return [sanitize(v) for v in value]
    if isinstance(value, str):
        return _VALUE.sub("[REDACTED]", value)
    return value


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode("utf-8")


def chunks(events, limit):
    """Never silently drop or split an event; large bodies must be referenced first."""
    part = []
    for event in events:
        if len(encode([event])) > limit:
            raise ValueError("log_event_exceeds_chunk_budget")
        if part and len(json.dumps([*part, event], ensure_ascii=False).encode()) > limit:
            yield part
            part = []
        part.append(event)
    if part:
        yield part
