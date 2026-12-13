"""Decode only the bounded error contract of our pinned Iwencai MCP service."""
from finance_multiagent.infrastructure.mcp.client import McpClient
from finance_multiagent.infrastructure.mcp.client import _content
from finance_multiagent.shared.errors import DomainError


class IwencaiMcpClient(McpClient):
    def tool_error(self, result):
        raw = _content(result)
        error = raw.get('gateway_error') if isinstance(raw, dict) else None
        messages = {
            'permission_denied': '问财认证或权限不足', 'quota_exceeded': '问财额度不足',
            'rate_limited': '问财限流', 'upstream_timeout': '问财请求超时',
            'upstream_unavailable': '问财请求失败', 'contract_violation': '问财返回契约异常',
            'payload_too_large': '问财响应过大，请缩小范围', 'cancelled': '问财调用已取消',
            'source_unconfigured': '问财服务未配置上游凭据',
        }
        if not isinstance(error, dict) or error.get('code') not in messages:
            return super().tool_error(result)
        code = error['code']
        retryable = error.get('retryable') is True and code in {'rate_limited', 'upstream_timeout', 'upstream_unavailable'}
        details = {'tool_error': not retryable}
        retry = error.get('retry_after')
        if type(retry) is int and 0 <= retry <= 999999:
            details['retry_after'] = retry
        return DomainError(code, messages[code], details, retryable=retryable)
