from typing import Protocol


class StructuredOutputError(ValueError):
    """A complete provider response violated the requested final-result schema."""

    def __init__(self, message, *, reason="invalid", rule=None):
        super().__init__(message)
        # Only fixed categories can enter telemetry or a subsequent prompt.
        if reason not in {"invalid_json", "not_object", "schema", "missing", "mixed", "unexpected",
                          "invalid", "repair_rejected"}:
            raise ValueError("unknown structured output category")
        self.reason = reason
        self.rule = rule if rule in {"required", "type", "enum", "const", "pattern", "additionalProperties",
                                    "anyOf", "oneOf", "minItems", "maxItems", "minLength", "maxLength"} else None

    def diagnostics(self):
        return {"error_code": "structured_output_" + self.reason,
                **({"schema_rule": self.rule} if self.rule else {})}


class ModelBackend(Protocol):
    def request_size(self, request) -> int: ...
    async def complete(self, request, context): ...
