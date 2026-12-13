from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import random
from time import time


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 0.1
    max_delay: float = 5.0

    def __post_init__(self):
        if self.max_attempts < 1 or self.base_delay < 0 or self.max_delay < 0:
            raise ValueError("invalid retry limits")

    def retryable(self, error):
        code = str(getattr(error, "code", "")).upper()
        if code in {"PERMISSION_DENIED", "APPROVAL_REQUIRED", "APPROVAL_REJECTED", "INVALID_ARGUMENT",
                    "CONTRACT_VIOLATION", "BUDGET_EXCEEDED", "QUOTA_EXCEEDED", "CANCELLED", "STALE_EXECUTION"}:
            return False
        status = getattr(error, "status_code", None)
        return (isinstance(error, (TimeoutError, ConnectionError)) or status in {408, 429, 500, 502, 503, 504}
                or bool(getattr(error, "retryable", False)))

    def delay(self, attempt, error):
        headers = getattr(getattr(error, "response", None), "headers", {})
        retry_after = headers.get("retry-after")
        if retry_after is not None:
            try:
                return max(0.0, float(retry_after))
            except (ValueError, TypeError):
                try:
                    return max(0.0, parsedate_to_datetime(retry_after).timestamp() - time())
                except (ValueError, TypeError, OverflowError):
                    # Malformed provider hints use the bounded exponential policy.
                    return self._backoff(attempt)
        return self._backoff(attempt)

    def _backoff(self, attempt):
        return min(self.max_delay, self.base_delay * 2 ** (attempt - 1)) * random.uniform(.8, 1.2)
