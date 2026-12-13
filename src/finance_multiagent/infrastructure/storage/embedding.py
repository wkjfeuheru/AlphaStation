"""DashScope's OpenAI-compatible text embedding interface."""
import math
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from finance_multiagent.shared.errors import DomainError

DEFAULT_MODEL = "text-embedding-v4"
DEFAULT_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
_MODEL_DIMS = {
    "text-embedding-v4": {64,128,256,512,768,1024,1536,2048},
    "text-embedding-v3": {64,128,256,512,768,1024},
}
_MAIL = re.compile(r"[\w.%+-]+@[\w.-]+\.[A-Za-z]{2,}")
_SECRET = re.compile(r"""(?i)\b(?:api[_-]?key|secret|password|token|authorization)\b\s*[:=]\s*(?:bearer\s+)?[^\s,;]+|\b(?:sk|pk)-[a-zA-Z0-9_-]{8,}""")
_NUMERIC_ID = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)|(?<!\d)\d{17}[\dXx](?!\d)")


def safe_text(text):
    if not isinstance(text, str):
        raise DomainError("invalid_argument", "向量化需要文本")
    text = _SECRET.sub("[保密字段]", _MAIL.sub("[邮箱]", _NUMERIC_ID.sub("[个人标识]", text)))
    text = " ".join(text.split())[:1500]
    if not text:
        raise DomainError("invalid_argument", "向量化文本为空")
    return text


def enabled():
    return os.getenv("FMA_S5_SEMANTIC_MEMORY") == "1"


@dataclass(frozen=True)
class DashScope:
    root: str
    key: str = field(repr=False)
    model: str = DEFAULT_MODEL
    dimensions: int = 1024
    revision: str = "v1"
    transport: httpx.BaseTransport | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        parsed = urlsplit(self.root)
        host = parsed.hostname or ""
        allowed = (host == "dashscope.aliyuncs.com" or host.endswith(".dashscope.aliyuncs.com")
                   or host == "dashscope-intl.aliyuncs.com"
                   or host.endswith(".maas.aliyuncs.com"))
        if not (allowed and parsed.scheme == "https" and parsed.netloc == host
                and parsed.path.rstrip("/") == "/compatible-mode/v1" and not parsed.query and not parsed.fragment):
            raise DomainError("invalid_argument", "DashScope 端点必须是阿里云 HTTPS 兼容入口")
        if not self.key or self.dimensions not in _MODEL_DIMS.get(self.model, ()) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,24}", self.revision):
            raise DomainError("embedding_unavailable", "DashScope 密钥、模型、维度或集合修订配置无效")

    @property
    def collection(self):
        return f"fma_memory_{self.model}_{self.dimensions}_{self.revision}"

    def embed(self, text):
        try:
            with httpx.Client(timeout=httpx.Timeout(5, connect=2), follow_redirects=False,
                              transport=self.transport, trust_env=False) as client:
                response = client.post(self.root.rstrip("/") + "/embeddings",
                    headers={"Authorization":"Bearer " + self.key}, json={"model":self.model,
                        "input":[safe_text(text)], "encoding_format":"float", "dimensions":self.dimensions})
                response.raise_for_status()
                payload = response.json()
            item, = payload["data"]
            result = item["embedding"]
            if item["index"] != 0 or payload["model"] != self.model or len(result) != self.dimensions:
                raise DomainError("embedding_contract", "DashScope 返回的模型或向量维度不匹配")
            if not all(type(v) in (float,int) and math.isfinite(v) for v in result) or not any(result):
                raise DomainError("embedding_contract", "DashScope 返回了无效向量")
            return result
        except (httpx.HTTPError, KeyError, TypeError, ValueError, OverflowError):
            raise DomainError("embedding_unavailable", "DashScope 向量服务暂不可用", retryable=True) from None


def provider():
    if not enabled():
        raise DomainError("embedding_unavailable", "未启用 DashScope 语义记忆")
    try:
        return DashScope(os.getenv("FMA_DASHSCOPE_EMBEDDING_BASE_URL") or DEFAULT_URL,
                         os.getenv("DASHSCOPE_API_KEY", ""), os.getenv("FMA_DASHSCOPE_EMBEDDING_MODEL",DEFAULT_MODEL),
                         int(os.getenv("FMA_DASHSCOPE_EMBEDDING_DIMENSIONS","1024")),
                         os.getenv("FMA_DASHSCOPE_EMBEDDING_REVISION","v1"))
    except ValueError:
        raise DomainError("embedding_unavailable", "DashScope 向量维度配置无效") from None
