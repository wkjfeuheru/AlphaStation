import hashlib
import json
from datetime import datetime, timezone

SECRET_KEYS = {"token", "api_key", "apikey", "authorization", "secret", "password", "key"}


def cache_key(workspace_id, qualified_name, params, as_of, *, connector_config=None):
    payload = json.dumps(
        {"workspace_id": workspace_id, "tool": qualified_name, "params": params, "as_of": as_of,
         "connector_config": connector_config},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def result_bytes(raw):
    return json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()


def normalize_invocation(*, server_id, original_name, params, raw, endpoint, cache_hit=False, fetched_at=None):
    fetched = fetched_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    encoded = result_bytes(raw)
    as_of = _find_as_of(raw)
    locator, snippet = _document_fields(raw) if server_id == "financekb" else (None, None)
    if server_id == "fuyao" and isinstance(raw, dict):
        data = raw.get("data")
        stamp = data.get("timestamp") if isinstance(data, dict) else None
        if isinstance(stamp, int) and 0 < stamp < 253402300800000:
            as_of = datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat()
    if not snippet:
        snippet = encoded.decode()[:500]
    pit = {"fuyao": "snapshot_only", "financekb": "not_applicable"}.get(server_id)
    warnings = []
    if server_id == "fuyao":
        warnings.append("fuyao 返回的是当前快照，不能当作历史时点数据")
    return {
        "source": server_id,
        "tool": f"{server_id}::{original_name}",
        "endpoint": endpoint,
        "params_redacted": _redact(params),
        "as_of": as_of,
        "fetched_at": fetched,
        "result_hash": hashlib.sha256(encoded).hexdigest(),
        "raw_result": raw,
        "snippet": snippet,
        "locator": locator,
        "status": "ok",
        "freshness": "unknown",
        "pit_quality": pit,
        "cache_hit": cache_hit,
        "warnings": warnings,
    }


def _redact(value):
    if isinstance(value, dict):
        return {key: ("[redacted]" if key.lower() in SECRET_KEYS else _redact(item)) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _find_as_of(raw):
    if isinstance(raw, dict):
        for key in ("as_of", "asOf", "trade_date", "date", "report_date"):
            if raw.get(key):
                return str(raw[key])[:32]
        for value in raw.values():
            found = _find_as_of(value)
            if found:
                return found
    if isinstance(raw, list):
        for item in raw[:20]:
            found = _find_as_of(item)
            if found:
                return found
    return None


def _document_fields(raw):
    hit = None
    if isinstance(raw, dict):
        hits = raw.get("hits") or raw.get("documents") or raw.get("chunks") or raw.get("results") or raw.get("items")
        if isinstance(hits, list) and hits:
            hit = hits[0]
        elif raw.get("doc_id") or raw.get("chunk_id"):
            hit = raw
    if not isinstance(hit, dict):
        return None, None
    doc_id = hit.get("doc_id") or hit.get("document_id") or hit.get("source")
    chunk_id = hit.get("chunk_id") or hit.get("id")
    parts = []
    if doc_id:
        parts.append("doc_id=" + str(doc_id))
    if chunk_id:
        parts.append("chunk_id=" + str(chunk_id))
    text = hit.get("text") or hit.get("snippet") or hit.get("content") or ""
    return (";".join(parts) or None), (str(text)[:500] or None)
