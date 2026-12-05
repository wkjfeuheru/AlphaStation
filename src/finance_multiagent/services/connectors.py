import logging
import os
import re
from urllib.parse import urlsplit

from redis.exceptions import RedisError
from sqlalchemy import select, text

from finance_multiagent.api.present import iso
from finance_multiagent.data.mcp_client import public_endpoint
from finance_multiagent.data.registry import McpRegistry, business_headers
from finance_multiagent.data.secrets import delete_secret, save_secret
from finance_multiagent.db.models import Connector
from ..core.domain import DomainError
from ..core.ids import encode_id, new_uuid
from finance_multiagent.services.access import current_user
from finance_multiagent.services.audit import record
from ..core.clock import now
from ..core.paging import decode_cursor, slice_page, typed

SLUG = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
LOG = logging.getLogger(__name__)
RESERVED = {"fuyao", "financekb", "workspace-files", "financekb-market","financekb-fundamentals",
            "financekb-macro","financekb-news"}
REGISTRY = McpRegistry()
BUILTINS = (
    ("fuyao", "fuyao 行情与财务", "DATA_GATEWAY_URL", "DATA_GATEWAY_KEY"),
    ("financekb", "financekb 知识库", "KNOWLEDGE_URL", "KNOWLEDGE_KEY"),
    ("financekb-market", "FinanceKB 行情", "FMA_FINANCEKB_MARKET_URL", "FMA_FINANCEKB_MARKET_KEY"),
    ("financekb-fundamentals", "FinanceKB 财务与估值", "FMA_FINANCEKB_FUNDAMENTALS_URL", "FMA_FINANCEKB_FUNDAMENTALS_KEY"),
    ("financekb-macro", "FinanceKB 宏观", "FMA_FINANCEKB_MACRO_URL", "FMA_FINANCEKB_MACRO_KEY"),
    ("financekb-news", "FinanceKB 公告", "FMA_FINANCEKB_NEWS_URL", "FMA_FINANCEKB_NEWS_KEY"),
)


def _lock_builtin(session, name):
    # The row itself cannot be locked until first discovery has created it.
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 782512006))"), {"name": name})


def ensure_builtins(session):
    for name, display, url_key, secret_key in BUILTINS:
        _lock_builtin(session, name)
        url = os.getenv(url_key, "").strip()
        if name.startswith("financekb-") and not url:
            continue
        auth_ref = "env:" + secret_key if url and os.getenv(secret_key) else None
        headers = {"auth_type": "bearer" if auth_ref else "none"}
        if name == "fuyao" and auth_ref:
            headers = {"auth_type": "header", "header_name": "X-api-key"}
        row = session.scalar(select(Connector).where(Connector.name == name))
        stamp = now()
        if row is None:
            row = Connector(
                id=new_uuid(), name=name, display_name=display, kind="mcp", transport="streamable_http",
                endpoint=url or "http://unconfigured.invalid",
                auth_ref=auth_ref, headers_json=headers, is_builtin=True, enabled=True, status="down",
                capabilities=[], discovered_tools=[], enabled_tools=[], last_error=None if url else "未配置端点",
                created_by="system", created_at=stamp, updated_at=stamp,
            )
            session.add(row)
            session.commit()
        elif url:
            previous = (row.endpoint, row.auth_ref, row.headers_json)
            row.endpoint = url
            if not row.auth_ref or row.auth_ref.startswith("env:"):
                row.auth_ref = auth_ref
                row.headers_json = headers
            if previous != (row.endpoint, row.auth_ref, row.headers_json):
                row.updated_at = stamp
                session.commit()
        if url and row.enabled:
            try:
                REGISTRY.handshake(session, row)
            except DomainError:
                pass
        elif not url:
            row.status = "down"
            row.last_error = "未配置端点"
            row.updated_at = stamp
            session.commit()
    ensure_workspace_files(session)


def ensure_workspace_files(session):
    from finance_multiagent.services.workspace_files import discovered_tools

    _lock_builtin(session, "workspace-files")
    tools = discovered_tools()
    names = [item["name"] for item in tools]
    row = session.scalar(select(Connector).where(Connector.name == "workspace-files"))
    stamp = now()
    if row is None:
        session.add(
            Connector(
                id=new_uuid(),
                name="workspace-files",
                display_name="工作区文件",
                kind="mcp",
                transport="internal",
                endpoint="internal://workspace-files",
                auth_ref=None,
                headers_json={"auth_type": "none"},
                is_builtin=True,
                enabled=True,
                status="ok",
                capabilities=["files"],
                discovered_tools=tools,
                enabled_tools=names,
                last_error=None,
                created_by="system",
                created_at=stamp,
                updated_at=stamp,
            )
        )
        session.commit()
        return
    row.discovered_tools = tools
    row.capabilities = ["files"]
    row.transport = "internal"
    row.endpoint = row.endpoint or "internal://workspace-files"
    row.enabled_tools = [name for name in (row.enabled_tools or names) if name in names] or names
    row.status = "ok"
    row.last_error = None
    row.updated_at = stamp
    session.commit()


def list_connectors(session, status, enabled, builtin, query, cursor, limit):
    current_user(session)
    limit = _limit(limit)
    stmt = select(Connector)
    if status:
        stmt = stmt.where(Connector.status == status)
    if enabled in {"true", "false"}:
        stmt = stmt.where(Connector.enabled.is_(enabled == "true"))
    if builtin in {"true", "false"}:
        stmt = stmt.where(Connector.is_builtin.is_(builtin == "true"))
    if query:
        stmt = stmt.where(Connector.display_name.ilike("%" + query + "%"))
    if cursor:
        created, name = decode_cursor(cursor, 2)
        created = typed(created, "dt")
        stmt = stmt.where((Connector.created_at < created) | ((Connector.created_at == created) & (Connector.name < name)))
    rows = session.scalars(stmt.order_by(Connector.created_at.desc(), Connector.name.desc()).limit(limit + 1)).all()
    rows, next_cursor = slice_page(rows, limit, ("created_at", "name"))
    return [connector_body(row) for row in rows], next_cursor


def get_connector(session, name):
    current_user(session)
    return connector_body(_row(session, name))


def create_connector(session, payload, request_id):
    user = current_user(session)
    name = str(payload.get("id") or "")
    if not SLUG.match(name) or name in RESERVED:
        raise DomainError("invalid_argument", "连接器 ID 需为小写 slug，且不能与内置名称冲突")
    transport = _transport(payload.get("transport"))
    endpoint = _endpoint(payload.get("endpoint"))
    if session.scalar(select(Connector.id).where(Connector.name == name)) is not None:
        raise DomainError("conflict", "连接器已存在")
    raw_secret, auth_headers = _auth(payload.get("auth"))
    headers = {**_business_headers(payload.get("headers", {})), **auth_headers}
    enabled = _enabled(payload.get("enabled", True))
    auth_ref = save_secret(raw_secret) if raw_secret is not None else None
    stamp = now()
    row = Connector(
        id=new_uuid(), name=name, display_name=str(payload.get("display_name") or name), kind="mcp",
        transport=transport, endpoint=endpoint, auth_ref=auth_ref, headers_json=headers, is_builtin=False,
        enabled=enabled, status="down", capabilities=[], discovered_tools=[],
        enabled_tools=[], created_by=encode_id("us", user.id), created_at=stamp, updated_at=stamp,
    )
    try:
        if row.enabled:
            REGISTRY.handshake(session, row, commit=False)
        session.add(row)
        record(session, workspace_id=None, actor=user, action="connector.create", target_type="connector",
               target_id=row.id, detail={"name": name}, request_id=request_id)
        session.flush()
    except Exception:
        session.rollback()
        _retire_secret(auth_ref)
        raise
    session.commit()
    return connector_body(row)


def patch_connector(session, name, payload, request_id):
    user = current_user(session)
    row = _row(session, name, lock=True)
    if row.is_builtin and any(field in payload for field in ("id", "transport", "endpoint")):
        raise DomainError("builtin_immutable", "内置连接器不能修改传输或地址")
    endpoint = _endpoint(payload["endpoint"]) if "endpoint" in payload else row.endpoint
    transport = _transport(payload["transport"]) if "transport" in payload else row.transport
    enabled = _enabled(payload["enabled"]) if "enabled" in payload else row.enabled
    chosen = row.enabled_tools
    if "enabled_tools" in payload:
        discovered = {tool["name"] for tool in row.discovered_tools or []}
        chosen = payload["enabled_tools"]
        if not isinstance(chosen, list) or any(not isinstance(item, str) or item not in discovered for item in chosen):
            raise DomainError("invalid_argument", "只能启用已经发现的工具原名")
    old_ref = row.auth_ref
    auth_ref, headers = old_ref, row.headers_json or {}
    if "headers" in payload:
        headers = {
            **_business_headers(payload["headers"]),
            **{key: headers[key] for key in ("auth_type", "header_name") if key in headers},
        }
    if "auth" in payload:
        raw_secret, auth_headers = _auth(payload["auth"])
        headers = {**business_headers(headers), **auth_headers}
        auth_ref = save_secret(raw_secret) if raw_secret is not None else None
    try:
        if payload.get("display_name"):
            row.display_name = str(payload["display_name"])
        row.endpoint, row.transport, row.enabled, row.enabled_tools = endpoint, transport, enabled, chosen
        row.auth_ref, row.headers_json = auth_ref, headers
        row.updated_at = now()
        record(session, workspace_id=None, actor=user, action="connector.update", target_type="connector",
               target_id=row.id, detail={"fields": sorted(payload)}, request_id=request_id)
        session.flush()
    except Exception:
        session.rollback()
        if auth_ref != old_ref:
            _retire_secret(auth_ref)
        raise
    # If the commit outcome is unknown, keep both references. Deleting either could break the connector.
    session.commit()
    if auth_ref != old_ref:
        _retire_secret(old_ref)
    return connector_body(row)


def delete_connector(session, name, request_id):
    user = current_user(session)
    row = _row(session, name, lock=True)
    if row.is_builtin:
        raise DomainError("builtin_immutable", "内置连接器不能删除")
    auth_ref = row.auth_ref
    record(session, workspace_id=None, actor=user, action="connector.delete", target_type="connector",
           target_id=row.id, detail={"name": name}, request_id=request_id)
    session.delete(row)
    session.commit()
    _retire_secret(auth_ref)


def test_connector(session, name):
    current_user(session)
    row = _row(session, name, lock=True)
    try:
        result = REGISTRY.handshake(session, row)
    except DomainError:
        raise
    result["checked_at"] = iso(result["checked_at"])
    return result


def connector_body(row):
    headers = row.headers_json or {}
    auth_type = headers.get("auth_type") or ("bearer" if row.auth_ref else "none")
    enabled = set(row.enabled_tools or [])
    return {
        "id": row.name, "display_name": row.display_name, "kind": row.kind, "transport": row.transport,
        "endpoint": public_endpoint(row.endpoint),
        "auth": {"type": auth_type, "header_name": headers.get("header_name")},
        "is_builtin": row.is_builtin, "enabled": row.enabled, "status": row.status,
        "capabilities": list(row.capabilities or []),
        "discovered_tools": [{**tool, "enabled": tool.get("name") in enabled} for tool in row.discovered_tools or []],
        "enabled_tools": list(row.enabled_tools or []), "last_error": row.last_error,
        "last_checked_at": iso(row.last_checked_at), "latency_ms": row.latency_ms,
        "created_by": row.created_by, "created_at": iso(row.created_at), "updated_at": iso(row.updated_at),
    }


def _row(session, name, *, lock=False):
    query = select(Connector).where(Connector.name == name)
    row = session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise DomainError("not_found", "连接器不存在")
    return row


def _auth(auth):
    kind = auth.get("type") if isinstance(auth, dict) else None
    if kind not in ("none", "bearer", "header"):
        raise DomainError("invalid_argument", "auth.type 仅支持 none、bearer 或 header")
    headers = {"auth_type": kind}
    if kind == "none":
        return None, headers
    secret = auth.get("token") if kind == "bearer" else auth.get("header_value")
    if not _header_value(secret):
        raise DomainError("invalid_argument", "启用认证时需要密钥")
    if kind == "header":
        name = auth.get("header_name") or "X-API-Key"
        if (not isinstance(name, str) or not HEADER_NAME.fullmatch(name)
                or name.lower() in {"accept", "auth_type", "connection", "content-length", "content-type",
                                      "header_name", "host", "mcp-protocol-version", "mcp-session-id",
                                      "transfer-encoding"}):
            raise DomainError("invalid_argument", "认证头名称无效")
        headers["header_name"] = name
    return secret, headers


def _header_value(value):
    return isinstance(value, str) and bool(value) and value == value.strip() and all(
        " " <= ch <= "~" for ch in value
    )


def _business_headers(raw):
    if not isinstance(raw, dict) or any(
        not HEADER_NAME.fullmatch(key) or not _header_value(value) for key, value in raw.items()
    ):
        raise DomainError("invalid_argument", "请求头名称或内容无效")
    allowed = business_headers(raw)
    if allowed != raw:
        raise DomainError("invalid_argument", "认证和协议请求头须使用专用配置")
    return allowed


def _endpoint(value):
    if isinstance(value, str):
        try:
            url = urlsplit(value)
            if url.scheme == "https" and url.hostname and not url.username and not url.password:
                return value
        except ValueError:
            pass
    raise DomainError("invalid_argument", "endpoint 需为 https URL")


def _transport(value):
    if value not in ("streamable_http", "sse"):
        raise DomainError("invalid_mcp_transport", "P0 仅支持 streamable_http 或 sse")
    return value


def _enabled(value):
    if not isinstance(value, bool):
        raise DomainError("invalid_argument", "enabled 须为布尔值")
    return value


def _retire_secret(ref):
    if ref:
        try:
            delete_secret(ref)
        except RedisError:
            LOG.warning("Retired connector credential could not be deleted")


def _limit(limit):
    from finance_multiagent.services.workspaces import _limit as workspace_limit
    return workspace_limit(limit)
