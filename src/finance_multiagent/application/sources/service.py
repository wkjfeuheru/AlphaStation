import hashlib
import json
import re
import time
from io import BytesIO
from pathlib import Path
from datetime import datetime
from opentelemetry.trace import get_current_span
from finance_multiagent.infrastructure.cache.source_cache import SourceCache
from finance_multiagent.application.sources import cache_policy

from finance_multiagent.infrastructure.events.tracing import tracer
from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_multiagent.infrastructure.mcp.client import public_endpoint
from finance_multiagent.application.sources.normalize import cache_key
from finance_multiagent.application.sources.normalize import normalize_invocation
from finance_multiagent.application.sources.normalize import result_bytes
from finance_multiagent.application.sources.surface import classify_tool
from finance_multiagent.application.sources.surface import preset_enabled_tools
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.infrastructure.storage.objects import bucket_name
from finance_multiagent.infrastructure.storage.objects import object_store
from finance_multiagent.application.provenance.writer import release_result
from finance_multiagent.shared.clock import now
from finance_multiagent.infrastructure.cache import admission as pressure
from finance_multiagent.shared.serialization import digest


INLINE_RESULT_BYTES = 200_000
MAX_RESULT_BYTES = 50 * 1024 * 1024
TOKEN_EVICT = 40_000


class SourceService:
    """Scoped data/provenance service; tool dispatch belongs to the Harness."""
    def __init__(self, *, client_factory=None, cache=None):
        self.cache = cache if cache is not None else SourceCache()
        self.client_factory = client_factory

    def client(self, connector):
        return (self.client_factory or _client)(connector)

    @tracer.start_as_current_span("tool.gateway", record_exception=False, set_status_on_exception=False)
    def call(self, session: Session, *, connector_name, original_name, params, workspace_id, turn_id,
             plan_id, task_run_id, agent, thread_id=None, tool_call_id=None, workspace_root=None, fresh=False, deadline=None, expected_view=None):
        from finance_multiagent.application.provenance import evidence
        from finance_multiagent.application.sources.iwencai import require_active
        require_active(connector_name)
        connector = self._connector(session, connector_name)
        tool = classify_tool(connector.name, original_name)
        tool.ensure_callable(connector_enabled=connector.enabled, enabled_tools=list(connector.enabled_tools or []))
        policy = evidence.authorize(session, connector, original_name, workspace_id)
        if policy is not None and connector.name != "iwencai":
            tool = classify_tool(connector.name, original_name, policy=policy)
        if expected_view is not None and expected_view != tool:
            raise DomainError("permission_denied", "工具执行契约已变化，请刷新授权")

        as_of = None
        if isinstance(params, dict):
            as_of = params.get("as_of") or params.get("date") or params.get("trade_date")
        config = (
            str(connector.id), connector.endpoint, connector.transport, connector.auth_ref,
            connector.headers_json, str(connector.updated_at), str(policy.id) if policy else None,
        )
        from finance_multiagent.application.sources.iwencai import TOOLS
        from finance_multiagent.infrastructure.persistence.models.knowledge import ProvenanceAccess
        from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
        kind, cutoff = cache_policy.window(original_name, params or {}, now(), fresh=fresh)
        key = None
        if (policy and policy.use.get("ttl_seconds") and kind and connector.name == "iwencai"
                and TOOLS[original_name].get("read_only") and connector.transport != "internal"):
            config += (policy.use["schema_hash"], kind, cutoff.isoformat() if cutoff else None)
            key = cache_key(str(workspace_id), tool.qualified_name, params or {}, as_of, connector_config=config)
        span = get_current_span()
        from finance_multiagent.harness.runtime.invocations import call_deadline
        if deadline is None:
            deadline = call_deadline.get()
        timeout = 5 if deadline is None else max(0, min(5, deadline - time.time()))
        with self.cache.acquire(workspace_id, key, timeout=timeout) as slot:
            span.set_attribute("source.cache_waited", slot.waited)
            if deadline is not None and time.time() >= deadline:
                raise DomainError("upstream_timeout", "查询已超时")
            if slot.waited:
                session.refresh(connector)
                tool.ensure_callable(connector_enabled=connector.enabled, enabled_tools=connector.enabled_tools or [])
                if str(connector.updated_at) != config[5]:
                    raise DomainError("source_authorization_required", "等待查询期间数据连接已变化")
                require_current = evidence.authorize(session, connector, original_name, workspace_id)
                if require_current.id != policy.id:
                    raise DomainError("source_authorization_required", "等待查询期间来源授权已变化")
            cached = None
            parent_expiry = None
            if slot.entry is not None:
                try:
                    item = slot.entry
                    ident = decode_id("prv", item["provenance_id"])
                    parent = session.get(ProvenanceRecord, ident, populate_existing=True)
                    access = session.get(ProvenanceAccess, ident, populate_existing=True)
                    if (not parent or not access or access.policy_id != policy.id
                            or parent.workspace_id != workspace_id or parent.source != connector.name
                            or parent.tool != tool.qualified_name or parent.status != "ok" or parent.cache_hit
                            or parent.result_hash != item["result_hash"] or item["key"] != key
                            or item["expires_ms"] <= now().timestamp() * 1000
                            or cache_policy.expiry(kind, cutoff, parent.fetched_at, policy, access.expires_at) <= now()):
                        raise DomainError("provenance_incomplete", "来源缓存已失效")
                    previous = read_provenance_result(session, parent)
                    if hashlib.sha256(result_bytes(previous)).hexdigest() != parent.result_hash:
                        raise DomainError("provenance_incomplete", "来源缓存摘要不匹配")
                    if datetime.fromisoformat(item["fetched_at"]) != parent.fetched_at:
                        raise ValueError("invalid fetch time")
                    parent_expiry = access.expires_at
                    cached = previous, parent.endpoint, item["fetched_at"]
                except (DomainError, ValueError, KeyError, TypeError):
                    slot.state = "invalid"
                    self.cache.invalidate(workspace_id, key, slot)
            span.set_attribute("source.cache", slot.state)
            span.set_attribute("source.upstream", cached is None and connector.transport != "internal")
            cache_hit = cached is not None
            if cache_hit:
                raw, endpoint, fetched_at = cached
            elif connector.transport == "internal":
                from finance_multiagent.application.workspaces.tool_files import invoke as files_invoke

                raw = files_invoke(session, workspace_id, original_name, params or {})
                endpoint, fetched_at = connector.endpoint, now().isoformat(timespec="seconds")
            else:
                scope = pressure.key(workspace_id, str(connector.id), digest([connector.auth_ref,connector.endpoint,connector.headers_json]))
                ticket = pressure.admit(scope)
                try:
                    raw = self._upstream(connector, original_name, params or {})
                except DomainError as error:
                    fault = (error.code in {"upstream_timeout","upstream_unavailable","connector_handshake_failed"}
                             and not (error.details or {}).get("tool_error"))
                    pressure.settle(scope,ticket,failed=True if fault else None)
                    self._record_failure(connector, original_name, params, error)
                    raise
                pressure.settle(scope,ticket,failed=False)
                endpoint, fetched_at = public_endpoint(connector.endpoint), now().isoformat(timespec="seconds")
            if policy:
                evidence.release_check(session,connector,original_name,workspace_id,policy)
                if str(connector.updated_at) != config[5]:
                    raise DomainError("source_authorization_required", "查询期间连接器已变化")
                if cache_hit:
                    evidence.require_access(session, parent.id)
                if cache_hit and slot.entry["expires_ms"] <= now().timestamp() * 1000:
                    raise DomainError("upstream_timeout", "查询缓存已过期，请重新取数", retryable=True)
                raw, adapted = evidence.capture(connector.name,original_name,raw,policy)
            else:
                adapted = None
            raw, truncated_bytes = _cap_result(raw)
            if policy and truncated_bytes:
                raise DomainError("payload_too_large", "所用数据无法完整留存，请缩小查询范围")
            record = normalize_invocation(
                server_id=connector.name, original_name=original_name, params=params or {}, raw=raw,
                endpoint=endpoint, cache_hit=cache_hit, fetched_at=fetched_at,
            )
            result_ref = None
            evidence_ids = []
            if adapted:
                record["status"] = adapted.status
                record["as_of"] = None  # Response generation time is not observation time.
                record["warnings"] += [adapted.reason] if adapted.reason else []

            def persist(item):
                nonlocal result_ref, evidence_ids
                ident, result_ref = _insert_provenance(
                    session, item, connector, workspace_id, turn_id, plan_id, task_run_id, agent,
                    tool_call_id, thread_id, None if policy else workspace_root, truncated_bytes,
                )
                if policy:
                    evidence_ids = evidence.publish(session, ident, workspace_id, plan_id, policy, adapted, expires_at=parent_expiry)
                return ident

            released = release_result(record, persist)
            session.commit()
            if slot.owner and record["status"] == "ok":
                access = session.get(ProvenanceAccess, decode_id("prv", released["provenance_id"]))
                fetched = datetime.fromisoformat(fetched_at)
                if kind == "history" and any(f.get("adjustment") in {"qfq", "hfq"}
                        for item in adapted.items for f in item.get("financial_facts", {}).values()):
                    kind = "adjusted"
                expires = cache_policy.expiry(kind, cutoff, fetched, policy, access.expires_at)
                if expires > now():
                    removed = self.cache.store(workspace_id, key, slot, {
                        "provenance_id": released["provenance_id"], "result_hash": record["result_hash"],
                        "key": key, "fetched_at": fetched_at, "expires_ms": int(expires.timestamp() * 1000),
                        "observed_at": (adapted.items[0].get("observed_at") if adapted and len(adapted.items)==1 else None),
                    })
                    span.set_attribute("source.cache_evictions", max(0, removed))
        from finance_multiagent.harness.capabilities.telemetry.service import preview_parts

        from .financial_facts import preview
        facts = preview(adapted.items, evidence_ids) if adapted else []
        encoded = result_bytes(raw).decode("utf-8", "replace")
        head, tail = preview_parts(encoded)
        return {
            **released,
            "result_artifact_ref": result_ref,
            "preview_head": head,
            "preview_tail": tail,
            "result_file": None if not isinstance(result_ref, dict) else result_ref.get("path"),
            "truncated_bytes": truncated_bytes,
            "evidence_ids": evidence_ids,
            "financial_facts": facts,
        }

    def handshake(self, session: Session, connector, *, commit=True):
        if connector.transport == "internal" or connector.name == "workspace-files":
            connector.status = "ok"
            connector.last_error = None
            connector.last_checked_at = now()
            if commit:
                session.commit()
            return {"id": connector.name, "status": "ok", "reachable": True, "data_coverage": "unverified", "latency_ms": 0,
                    "checked_at": connector.last_checked_at, "tools_discovered": len(connector.discovered_tools or []),
                    "message": None}
        started = time.perf_counter()
        try:
            with self.client(connector) as client:
                listed = client.list_tools()
                if connector.name == "iwencai":
                    from finance_multiagent.application.sources.iwencai import validate_catalog
                    validate_catalog(listed)
        except DomainError as error:
            connector.status = "down"
            connector.last_error = error.message
            connector.last_checked_at = now()
            if commit:
                session.commit()
            raise
        elapsed = int((time.perf_counter() - started) * 1000)
        discovered = []
        for item in listed:
            name = item.get("name")
            if not name:
                continue
            view = classify_tool(connector.name, name)
            discovered.append({
                "name": name,
                "description": item.get("description") or "",
                "input_schema": item.get("inputSchema") or {"type": "object", "properties": {}},
                "capabilities": list(view.capabilities),
            })
        first_discovery = not connector.discovered_tools
        connector.discovered_tools = discovered
        connector.capabilities = sorted({cap for tool in discovered for cap in tool["capabilities"]})
        names = [tool["name"] for tool in discovered]
        if first_discovery and not connector.enabled_tools:
            connector.enabled_tools = preset_enabled_tools(connector.name, names) if connector.is_builtin else []
        else:
            connector.enabled_tools = [name for name in connector.enabled_tools or [] if name in names]
        connector.status = "ok"
        connector.last_error = None
        connector.latency_ms = elapsed
        connector.last_checked_at = now()
        if commit:
            session.commit()
        return {"id": connector.name, "status": "ok", "reachable": True, "data_coverage":"unverified", "latency_ms": elapsed,
                "checked_at": connector.last_checked_at, "tools_discovered": len(discovered), "message": None}

    def _connector(self, session, name):
        from finance_multiagent.infrastructure.persistence.models.models import Connector
        from finance_multiagent.application.sources.iwencai import require_active
        require_active(name)
        row = session.scalar(select(Connector).where(Connector.name == name).execution_options(populate_existing=True))
        if row is None:
            raise DomainError("not_found", "连接器不存在")
        return row

    def _upstream(self, connector, original_name, params):
        with self.client(connector) as client:
            definitions = client.list_tools()
            if connector.name == "iwencai":
                from finance_multiagent.application.sources.iwencai import validate_call
                validate_call(definitions, connector.discovered_tools, original_name, params)
            else:
                # A live MCP response must still match the administrator-reviewed input schema.
                from finance_multiagent.application.provenance.evidence import schema_hash
                matches = [item for item in definitions if item.get("name") == original_name]
                if (len(matches) != 1 or not isinstance(matches[0].get("inputSchema"), dict)
                        or digest(matches[0]["inputSchema"]) != schema_hash(connector, original_name)):
                    raise DomainError("contract_violation", "自定义工具参数契约已变化，请重新发现并核验来源授权")
            return client.call_tool(original_name, params)

    def _record_failure(self, connector, original_name, params, error):
        # The caller persists the failed attempt when a session is available.
        error.details = {**(error.details or {}), "tool": f"{connector.name}::{original_name}",
                         "params": _safe(params)}


def _client(connector):
    from finance_multiagent.application.runtime import dependencies
    from finance_multiagent.application.sources.iwencai import require_active
    require_active(connector.name)
    return dependencies().mcp_client(connector)


from finance_multiagent.application.sources.transports import business_headers


def _cap_result(raw):
    content = result_bytes(raw)
    if len(content) <= MAX_RESULT_BYTES:
        return raw, 0
    extra = len(content) - MAX_RESULT_BYTES
    wrapped = {
        "truncated": True,
        "truncated_bytes": extra,
        "preview": content[:MAX_RESULT_BYTES].decode("utf-8", "replace"),
    }
    return wrapped, extra


def _safe_result_filename(value):
    original = str(value)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", original).strip(" .")
    changed = name != original
    if len(name) > 100:
        name, changed = name[:100], True
    if not name or name in {".", ".."}:
        name, changed = "result", True
    if changed:
        name = f"{name[:80]}-{hashlib.sha256(original.encode('utf-8')).hexdigest()[:12]}"
    return name


def _insert_provenance(session, record, connector, workspace_id, turn_id, plan_id, task_run_id, agent,
                       tool_call_id=None, thread_id=None, workspace_root=None, truncated_bytes=0):
    from finance_multiagent.harness.capabilities.telemetry.service import estimate_tokens
    from finance_multiagent.harness.capabilities.telemetry.service import eviction_policy
    from finance_multiagent.infrastructure.persistence.models.models import Artifact
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.shared.serialization import parse_timestamp
    from finance_multiagent.shared.ids import encode_id as public_id
    from finance_multiagent.harness.runtime.ownership import owner_columns
    from finance_multiagent.harness.runtime.ownership import INVOCATION
    owner = owner_columns(plan_id, task_run_id)
    identity = new_uuid()
    raw = record["raw_result"]
    content = result_bytes(raw)
    ref = None
    tokens = estimate_tokens(content.decode("utf-8", "replace"))
    offload = (
        tokens > TOKEN_EVICT
        and eviction_policy(record.get("tool") or "") != "never"
        and workspace_root
        and thread_id
        and tool_call_id
    )
    if offload:
        folder = Path(workspace_root) / "threads" / public_id("th", thread_id) / "tool_results"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{_safe_result_filename(tool_call_id)}.json"
        path.write_bytes(content)
        path.with_name(path.name + ".meta.json").write_text(
            json.dumps(
                {"sha256": record["result_hash"], "bytes": len(content), "tokens": tokens, "truncated_bytes": truncated_bytes},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        ref = {
            "path": str(path),
            "sha256": record["result_hash"],
            "bytes": len(content),
            "tokens": tokens,
            "tool_call_id": tool_call_id,
            "truncated_bytes": truncated_bytes,
        }
        raw = None
    elif len(content) > INLINE_RESULT_BYTES:
        artifact_id = new_uuid()
        bucket = bucket_name()
        key = f"provenance/{workspace_id.hex}/{artifact_id.hex}.json"
        object_store().put_object(bucket, key, BytesIO(content), len(content), content_type="application/json")
        session.add(Artifact(
              id=artifact_id, workspace_id=workspace_id, plan_id=plan_id, **owner,
            kind="file", logical_id=f"provenance/{identity.hex}", version=1,
            storage_uri=f"s3://{bucket}/{key}", mime="application/json", size_bytes=len(content),
            sha256=record["result_hash"], created_by="mcp", created_at=now(),
        ))
        ref = {"artifact_id": encode_id("art", artifact_id), "version": 1,
               "content_hash": "sha256:" + record["result_hash"]}
        raw = None
    elif isinstance(raw, list):
        raw = {"items": raw}
    elif not isinstance(raw, dict):
        raw = {"value": raw}
    session.add(ProvenanceRecord(
        id=identity, workspace_id=workspace_id, turn_id=turn_id, plan_id=plan_id,
        invocation_id=INVOCATION.get(), **owner,
        agent=agent, source=record["source"], tool=record["tool"], endpoint=record["endpoint"],
        params_hash=hashlib.sha256(json.dumps(record["params_redacted"], sort_keys=True).encode()).hexdigest(),
        params_redacted=record["params_redacted"], as_of=parse_timestamp(record["as_of"]),
        fetched_at=parse_timestamp(record["fetched_at"]), result_hash=record["result_hash"],
        raw_result=raw, result_artifact_ref=ref, snippet=record["snippet"],
        locator=record["locator"], status=record["status"], freshness=record["freshness"],
        pit_quality=record["pit_quality"], request_id=encode_id("req", identity), cache_hit=record["cache_hit"],
        warnings=record["warnings"], created_at=now(),
    ))
    session.flush()
    return encode_id("prv", identity), ref


def read_by_id(session, provenance_id, workspace_id):
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord

    row = session.get(ProvenanceRecord, decode_id("prv", provenance_id))
    if row is None or row.workspace_id != workspace_id:
        raise DomainError("not_found", "溯源记录不存在或不属于当前工作区")
    return read_provenance_result(session, row)


def read_provenance_result(session, row):
    from finance_multiagent.infrastructure.persistence.models.models import Artifact
    from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
    from finance_multiagent.application.provenance.evidence import require_access

    if getattr(row,"id",None) is not None:
        require_access(session,row.id)

    ref = row.result_artifact_ref
    if ref is None:
        return row.raw_result
    if ref.get("path"):
        try:
            payload = Path(ref["path"]).read_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            expected = ref.get("sha256") or row.result_hash
            if digest != expected or digest != row.result_hash:
                raise ValueError("mismatched workspace offload")
            return json.loads(payload)
        except Exception as exc:
            raise DomainError("provenance_incomplete", "来源原件不可用或校验失败") from exc
    try:
        artifact = session.get(Artifact, decode_id("art", ref["artifact_id"]))
        expected_hash = "sha256:" + row.result_hash
        if (
            artifact is None or artifact.workspace_id != row.workspace_id or artifact.plan_id != row.plan_id
            or artifact.task_run_id != row.task_run_id or artifact.version != ref["version"]
            or artifact.sha256 != row.result_hash or ref["content_hash"] != expected_hash
        ):
            raise ValueError("mismatched provenance artifact")
        return json.loads(read_artifact(artifact))
    except Exception as exc:
        raise DomainError("provenance_incomplete", "来源原件不可用或校验失败") from exc


def _safe(params):
    from finance_multiagent.application.sources.normalize import normalize_invocation
    return normalize_invocation(server_id="x", original_name="x", params=params, raw={}, endpoint="").get("params_redacted")


def failure_record(server_id, original_name, params, endpoint, message):
    record = normalize_invocation(server_id=server_id, original_name=original_name, params=params,
                                  raw={"error": message}, endpoint=public_endpoint(endpoint))
    record["status"] = "error"
    record["snippet"] = message
    record["warnings"] = [*record["warnings"], message]
    return record
