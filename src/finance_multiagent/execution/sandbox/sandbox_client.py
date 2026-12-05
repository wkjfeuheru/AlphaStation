"""Only trusted workers talk to the Broker's private control socket."""
from functools import lru_cache
import os
from time import monotonic

import httpx

from ...core.domain import DomainError


@lru_cache(maxsize=1)
def connection():
    return httpx.Client(transport=httpx.HTTPTransport(uds="/broker/service.sock"), base_url="http://sandbox/v2/",
                        timeout=httpx.Timeout(5, connect=1))


def request(method, resource, *, payload=None, missing=False, binary=False):
    try:
        response = connection().request(method, resource, json=payload)
        if missing and response.status_code == 404:
            return None
        response.raise_for_status()
        return response.content if binary else response.json()
    except httpx.HTTPStatusError as exc:
        try:
            detail = exc.response.json().get("detail", "")
        except ValueError:
            detail = ""
        codes = {"sandbox_image_changed", "sandbox_timeout", "sandbox_input_unavailable",
                 "sandbox_start_unconfirmed", "sandbox_call_not_found", "sandbox_disconnected",
                 "sandbox_still_running", "sandbox_stop_unconfirmed"}
        code = detail if isinstance(detail, str) and detail in codes else "sandbox_unavailable"
        raise DomainError(code, "沙箱 Broker 未完成请求", retryable=True) from None
    except (httpx.RequestError, ValueError):
        raise DomainError("sandbox_unavailable", "沙箱 Broker 暂不可用", retryable=True) from None


@lru_cache(maxsize=1)
def _capability(bucket):
    try:
        result = request("GET", "ready")
    except DomainError:
        return {}
    return result["images"] if result.get("protocol_version") == 1 else {}


def images():
    if os.getenv("FMA_S4_SANDBOX") != "1":
        return {}
    return _capability(int(monotonic() // 2))


def inspect(ident):
    return request("GET", f"executions/{ident}", missing=True)


def stop(ident):
    return request("POST", f"executions/{ident}/stop", missing=True)


def release(ident):
    return request("DELETE", f"executions/{ident}", missing=True)
