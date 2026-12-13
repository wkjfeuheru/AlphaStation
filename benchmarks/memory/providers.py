"""Explicit live transport for the benchmark. Cache only final structured answers."""

import os
from time import monotonic
import httpx
from .dataset import parse
from ..harness.dataset import write_json, encoded, digest
from ..harness.ledger import BudgetStop
from finance_multiagent.harness.runtime.session_logs import sanitize

PRO = "deepseek-v4-pro"
REVIEW = "glm-5.4"
LEGACY_REVIEW = "qwen3.7-plus"
REVIEW_LIMIT = 4096
REVIEW_EFFORT = "low"
FLASH = "deepseek-flash"


class Metered:
    def __init__(self, ledger, phase, *, live=False, transport=None):
        self.ledger, self.phase, self.live, self.transport = (
            ledger,
            phase,
            live,
            transport,
        )
        self.cache = ledger.path.parent / "receipts"

    def ask(self, key, model, instruction, material, *, limit=None):
        if model not in (PRO, REVIEW, FLASH):
            raise ValueError("unsupported model")
        if not self.live:
            raise BudgetStop("offline mode")
        is_glm = model == REVIEW
        if limit is None:
            limit = REVIEW_LIMIT if is_glm else 2048
        if is_glm and limit > REVIEW_LIMIT:
            raise BudgetStop("review output limit exceeded")
        secret = os.getenv("DASHSCOPE_API_KEY" if is_glm else "FMA_MODEL_KEY")
        if not secret:
            raise BudgetStop("missing API credential")
        endpoint = (
            "https://dashscope.aliyuncs.com/compatible-mode/v1"
            if is_glm
            else "https://api.deepseek.com"
        )
        content = encoded(sanitize(material)).decode()
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": instruction},
                {"role": "user", "content": content},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": limit,
        }
        if is_glm:
            payload["reasoning_effort"] = REVIEW_EFFORT
        else:
            payload["temperature"] = 0
            payload["thinking"] = {"type": "disabled"}
        bound = len(encoded(payload)) + 1024
        signature = digest(payload)
        ident = digest([self.phase, key, model])
        path = self.cache / (ident + ".json")
        with httpx.Client(
            trust_env=False,
            transport=self.transport,
            timeout=150 if is_glm else 90,
        ) as client:
            receipt, started = self.ledger.reserve_for_send(
                self.phase, ident, model, signature, bound, limit
            )
            if receipt is not None:
                saved = parse(path.read_text(encoding="utf8"))
                if digest(saved) != receipt:
                    raise BudgetStop("receipt hash mismatch")
            else:
                start = monotonic()
                try:
                    response = client.post(
                        endpoint + "/chat/completions",
                        headers={"Authorization": "Bearer " + secret},
                        json=payload,
                    )
                    response.raise_for_status()
                    data = response.json()
                    usage = data["usage"]
                    n, m = usage["prompt_tokens"], usage["completion_tokens"]
                    self.ledger.quote(model, n, m)
                    saved = {
                        "model": data.get("model"),
                        "elapsed": monotonic() - start,
                        "usage": usage,
                        "hash": signature,
                        "content": sanitize(data["choices"][0]["message"]["content"]),
                        "finish": data["choices"][0]["finish_reason"],
                    }
                    write_json(path, saved)
                except Exception as exc:
                    self.ledger.unknown(ident)
                    # Persist before unwinding. A sibling may surface the budget stop first.
                    status = (
                        exc.response.status_code
                        if isinstance(exc, httpx.HTTPStatusError)
                        else None
                    )
                    write_json(
                        self.cache.parent / "usage" / ("unknown-" + ident + ".json"),
                        dict(
                            id=ident,
                            model=model,
                            exception=type(exc).__name__,
                            http_status=status,
                        ),
                    )
                    raise BudgetStop(
                        f"usage unknown {model} {ident} {type(exc).__name__} HTTP {status}"
                    ) from exc
                self.ledger.settle(ident, n, m, digest(saved), started=started)
        if is_glm and saved["model"] != model:
            raise BudgetStop("unexpected reviewer model")
        if saved["finish"] != "stop":
            raise ValueError("truncated or refused answer")
        return parse(saved["content"])

    def extraction(self, job, schema, prompt, values):
        return self.ask(
            [str(job.id), job.calls, schema.__name__, digest(values)],
            FLASH,
            prompt + "\n仅返回符合指定 schema 的 JSON。",
            {"schema": schema.model_json_schema(), "input": values},
        )
