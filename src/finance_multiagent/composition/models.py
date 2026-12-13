"""Model configuration and construction; SDK clients remain invocation-scoped."""
import os
from functools import lru_cache
from ..shared.errors import DomainError

def tiers():
    url = os.getenv("MODEL_URL", "").strip()
    try:
        concurrency = int(os.getenv("MODEL_MAX_CONCURRENCY", "4"))
    except ValueError:
        concurrency = 4
    rows = []
    for tier in ("fast", "standard", "strong"):
        name = os.getenv("MODEL_" + tier.upper(), "").strip()
        rows.append({
            "tier": tier, "model_name": name, "provider": "openai-compatible",
            "status": "online" if url and name else "offline", "max_concurrency": concurrency,
            "price_per_mtok": os.getenv("MODEL_PRICE_" + tier.upper(), "0") or "0",
            "latency_ms": None, "is_default": tier == "standard",
        })
    return rows


def require_tier(tier):
    found = next(item for item in tiers() if item["tier"] == tier)
    if found["status"] != "online":
        raise DomainError("upstream_unavailable", "云端模型未配置", {"tier": tier}, retryable=True)
    if not os.getenv("MODEL_KEY"):
        raise DomainError("upstream_unavailable", "云端模型未配置", {"tier": tier}, retryable=True)
    return found


def chat_model(tier, *, timeout=90, max_retries=1):
    found = require_tier(tier)
    return _model_client(found["model_name"], os.environ["MODEL_KEY"], os.environ["MODEL_URL"], timeout, max_retries)


@lru_cache(maxsize=12)
def _model_client(name, key, url, timeout, retries):
    from ..infrastructure.models.client import NativeChatModel
    return NativeChatModel(model=name, api_key=key, base_url=url, timeout=timeout)

