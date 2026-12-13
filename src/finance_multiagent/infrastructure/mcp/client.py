import json
import math
from itertools import count
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.infrastructure.mcp.deadline import CheckedStream
from finance_multiagent.infrastructure.mcp.deadline import bounded

PROTOCOL = "2025-03-26"
LEGACY_PROTOCOL = "2024-11-05"
MAX_RESPONSE_BYTES = 50 * 1024 * 1024


def public_endpoint(url):
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, "", ""))


class McpClient:
    """Streamable HTTP MCP session. Authorization headers stay on this object."""

    protocol = PROTOCOL

    def __init__(self, endpoint, token=None, timeout=20, *, header_name=None, tool_read_timeout=None,
                 headers=None, total_timeout=None):
        self.endpoint = endpoint
        self.headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
                        **(headers or {})}
        if token:
            self.headers[header_name or "Authorization"] = token if header_name else "Bearer " + token
        self.timeout = timeout
        self.tool_timeout = httpx.Timeout(timeout, read=tool_read_timeout or timeout)
        self.total_timeout = total_timeout if total_timeout is not None else max(timeout, tool_read_timeout or timeout)
        if not math.isfinite(self.total_timeout) or self.total_timeout <= 0:
            raise ValueError("MCP total timeout must be finite and positive")
        self._deadline = None
        self._sockets = set()
        self._client = httpx.Client(timeout=timeout, trust_env=False)
        self._ids = count(1)
        self._initialized = False

    def close(self):
        try:
            if self.headers.get("Mcp-Session-Id"):
                self._release_session()
        except (httpx.HTTPError, DomainError):
            pass
        finally:
            self._client.close()

    @bounded
    def _release_session(self):
        with self._client.stream("DELETE", self.endpoint, headers=self.headers,
                                 timeout=self._deadline.timeout(2), extensions={"trace": self._trace}) as response:
            self._watch_response(response)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def _initialize(self):
        if self._initialized:
            return
        opened = self._request({"jsonrpc": "2.0", "id": next(self._ids), "method": "initialize", "params": {
            "protocolVersion": self.protocol, "capabilities": {},
            "clientInfo": {"name": "finance-multiagent", "version": "0.1.0"},
        }})
        info = opened.get("result")
        if not isinstance(info, dict) or not isinstance(info.get("serverInfo"), dict):
            raise _protocol_error("MCP 握手未返回服务器信息")
        if self.protocol == PROTOCOL and isinstance(info.get("protocolVersion"), str):
            self.headers["MCP-Protocol-Version"] = info["protocolVersion"]
        self._request({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._initialized = True

    @bounded
    def list_tools(self):
        self._initialize()
        tools = []
        names, seen_cursors = set(), set()
        cursor = None
        while True:
            self._deadline.check()
            if len(seen_cursors) >= 100 or len(tools) > 10000:
                raise _protocol_error("MCP 工具清单超出分页限制")
            params = {} if cursor is None else {"cursor": cursor}
            listed = self._request({"jsonrpc": "2.0", "id": next(self._ids), "method": "tools/list", "params": params})
            result = listed.get("result")
            batch = result.get("tools") if isinstance(result, dict) else None
            if not isinstance(batch, list):
                raise _protocol_error("MCP 工具发现未返回有效清单")
            for item in batch:
                name = item.get("name") if isinstance(item, dict) else None
                if (not isinstance(name, str) or not name or name in names
                        or not isinstance(item.get("inputSchema"), dict)):
                    raise _protocol_error("MCP 工具名称、输入契约无效或重复")
                names.add(name)
                tools.append(item)
            cursor = result.get("nextCursor")
            if cursor in (None, ""):
                return tools
            if not isinstance(cursor, str) or cursor in seen_cursors:
                raise _protocol_error("MCP 工具清单分页游标无效")
            seen_cursors.add(cursor)

    @bounded
    def call_tool(self, name, arguments):
        message = self._request({"jsonrpc": "2.0", "id": next(self._ids), "method": "tools/call",
                                 "params": {"name": name, "arguments": arguments or {}}})
        if "error" in message:
            status = message["error"].get("code")
            code = {429:"rate_limited",-32029:"rate_limited",-32602:"invalid_argument",
                    401:"permission_denied",403:"permission_denied"}.get(status, "upstream_unavailable")
            raise DomainError(code, "上游调用失败", {"status": status}, retryable=code in {"rate_limited","upstream_unavailable"})
        result = message.get("result")
        if not isinstance(result, dict):
            raise _protocol_error("上游返回格式无效")
        if result.get("isError"):
            raise self.tool_error(result)
        return _content(result)

    def tool_error(self, result):
        # MCP tool-level errors do not establish a transport or server outage.
        return DomainError("upstream_unavailable", "上游工具未能处理请求", {"tool_error": True})

    def _check_deadline(self):
        if self._deadline is not None:
            self._deadline.check()

    def _trace(self, event, info):
        # httpcore exposes the connection through its trace extension before
        # response headers arrive, so slowly trickled headers are bounded too.
        if event in {"connection.connect_tcp.complete", "connection.start_tls.complete"}:
            stream = info["return_value"]
            connection = stream.get_extra_info("socket")
            if connection is not None:
                self._sockets.add(connection)
                try:
                    self._deadline.watch_socket(connection)
                except DomainError:
                    stream.close()
                    raise

    def _watch_response(self, response):
        self._deadline.watch(response)
        response.stream = CheckedStream(response.stream, self._check_deadline)

    @bounded
    def _request(self, payload):
        try:
            timeout = self.tool_timeout if payload.get("method") == "tools/call" else self.timeout
            with self._client.stream("POST", self.endpoint, headers=self.headers, json=payload,
                                     timeout=self._deadline.timeout(timeout), extensions={"trace": self._trace}) as response:
                self._watch_response(response)
                _check_status(response, payload["method"])
                session = response.headers.get("mcp-session-id")
                if session:
                    self.headers["Mcp-Session-Id"] = session
                if "id" not in payload:
                    return {}
                if "text/event-stream" in response.headers.get("content-type", ""):
                    return _stream_reply(_sse_events(response), payload["id"])
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_RESPONSE_BYTES:
                        raise _protocol_error("MCP 响应超出大小限制")
                return _reply(_json(data), payload["id"])
        except httpx.TimeoutException as error:
            raise DomainError("upstream_timeout", "数据源响应超时", retryable=True) from error
        except httpx.HTTPError as error:
            raise DomainError("connector_handshake_failed", "连接数据源失败", retryable=True) from error


class SseMcpClient(McpClient):
    """Legacy MCP transport with a persistent receive stream and separate POST endpoint."""

    protocol = LEGACY_PROTOCOL

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._stream_context = None
        self._messages = None
        self._post_endpoint = None

    def close(self):
        try:
            if self._stream_context is not None:
                self._stream_context.__exit__(None, None, None)
        finally:
            super().close()

    def _connect_stream(self):
        headers = {**self.headers, "Accept": "text/event-stream"}
        context = self._client.stream("GET", self.endpoint, headers=headers, timeout=self._deadline.timeout(self.tool_timeout),
                                      extensions={"trace": self._trace})
        response = context.__enter__()
        self._stream_context = context
        self._watch_response(response)
        self._stream_response = response
        _check_status(response, "initialize")
        if "text/event-stream" not in response.headers.get("content-type", ""):
            raise _protocol_error("MCP SSE 端点未返回事件流")
        self._messages = _sse_events(response)
        event, data = next(self._messages, ("", ""))
        if event != "endpoint":
            raise _protocol_error("MCP SSE 未返回消息接收地址")
        target = httpx.URL(urljoin(self.endpoint, data.strip()))
        source = httpx.URL(self.endpoint)
        if ((target.scheme, target.host, target.port) != (source.scheme, source.host, source.port)
                or target.userinfo):
            raise _protocol_error("MCP SSE 消息接收地址与服务来源不一致")
        self._post_endpoint = target

    @bounded
    def _request(self, payload):
        try:
            if self._post_endpoint is None:
                self._connect_stream()
            self._deadline.watch(self._stream_response)
            method = payload["method"]
            with self._client.stream(
                "POST", self._post_endpoint, headers=self.headers, json=payload,
                timeout=self._deadline.timeout(self.tool_timeout if method == "tools/call" else self.timeout),
                extensions={"trace": self._trace},
            ) as response:
                self._watch_response(response)
                _check_status(response, method)
            return _stream_reply(self._messages, payload["id"]) if "id" in payload else {}
        except httpx.TimeoutException as error:
            raise DomainError("upstream_timeout", "数据源响应超时", retryable=True) from error
        except httpx.HTTPError as error:
            raise _protocol_error("连接 MCP SSE 数据源失败") from error


def _check_status(response, method):
    if response.status_code == 429:
        raise DomainError("rate_limited", "上游限流", {"retry_after": response.headers.get("Retry-After")}, retryable=True)
    if not response.is_success:
        code = "connector_handshake_failed" if method in {"initialize", "tools/list"} else "upstream_unavailable"
        if response.status_code in {401, 403}:
            code = "permission_denied"
        elif 400 <= response.status_code < 500:
            code = "invalid_argument"
        raise DomainError(code, "数据源返回 " + str(response.status_code), retryable=response.status_code >= 500)


def _protocol_error(message):
    return DomainError("connector_handshake_failed", message, retryable=True)


def _json(data):
    try:
        return json.loads(data)
    except ValueError as error:
        raise _protocol_error("数据源返回了无法解析的内容") from error


def _sse_events(response):
    name, lines, size = "message", [], 0
    for line in response.iter_lines():
        size += len(line.encode("utf-8"))
        if size > MAX_RESPONSE_BYTES:
            raise _protocol_error("MCP SSE 响应超出大小限制")
        if not line:
            if lines:
                yield name, "\n".join(lines)
            name, lines, size = "message", [], 0
        elif line.startswith("event:"):
            name = line[6:].lstrip(" ")
        elif line.startswith("data:"):
            lines.append(line[5:].removeprefix(" "))
    if lines:
        yield name, "\n".join(lines)


def _reply(message, ident):
    if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or message.get("id") != ident
            or ("result" in message) == ("error" in message)
            or ("error" in message and not isinstance(message["error"], dict))):
        raise _protocol_error("MCP 未返回与请求匹配的 JSON-RPC 响应")
    return message


def _stream_reply(events, ident):
    for name, data in events:
        if name != "message":
            continue
        message = _json(data)
        for item in message if isinstance(message, list) else [message]:
            if isinstance(item, dict) and item.get("id") == ident and "method" not in item:
                return _reply(item, ident)
    raise _protocol_error("数据源没有返回完整事件")


def _content(result):
    structured = result.get("structuredContent")
    if structured is not None:
        return structured
    blocks = result.get("content") or []
    texts = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text":
            texts.append(block.get("text") or "")
    joined = "\n".join(texts).strip()
    if not joined:
        return {"content": blocks}
    try:
        parsed = json.loads(joined)
    except ValueError:
        return {"text": joined}
    return parsed if isinstance(parsed, (dict, list)) else {"value": parsed}
