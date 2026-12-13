"""Application header allowlist; concrete clients are supplied by composition."""

def business_headers(headers):
    reserved = {
        "accept", "auth_type", "authorization", "connection", "content-length", "content-type",
        "cookie", "header_name", "host", "mcp-protocol-version", "mcp-session-id",
        "proxy-authorization", "transfer-encoding",
    }
    return {
        key: value for key, value in headers.items()
        if key.lower() not in reserved and not any(part in key.lower() for part in ("key", "token", "secret"))
    }

