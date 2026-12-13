"""Trusted tool definitions and deterministic provider-facing names."""
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Callable


def model_name(name):
    safe = re.sub(r"[^a-zA-Z0-9_-]", "_", name)
    return safe if len(safe) <= 64 else safe[:47] + "_" + hashlib.sha256(name.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict
    handler: Callable
    read_only: bool = False
    caller_modes: frozenset[str] = frozenset({"direct"})
    idempotent: bool = False
    risk: str = "low"
    resource_policy: str | None = None
    executor_kind: str = "direct"
    version: str = "1"
    receipt_policy: str = "gateway"
    output_schema: dict | None = None

    @property
    def fingerprint(self):
        contract = {"name": self.name, "description": self.description, "schema": self.schema,
                    "read_only": self.read_only, "caller_modes": sorted(self.caller_modes),
                    "idempotent": self.idempotent, "risk": self.risk, "resource_policy": self.resource_policy,
                    "executor_kind": self.executor_kind, "version": self.version, "receipt_policy": self.receipt_policy}
        if self.output_schema is not None:
            contract['output_schema'] = self.output_schema
        return hashlib.sha256(json.dumps(contract, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()

    def definition(self):
        return {"name": model_name(self.name), "description": self.description, "parameters": self.schema}


class ToolRegistry:
    def __init__(self, source):
        self.source = source if callable(source) else lambda: tuple(source)

    def entries(self):
        entries = {}
        for spec in self.source():
            name = model_name(spec.name)
            if name in entries or name == "__harness_result":
                raise ValueError("duplicate or reserved tool name")
            if spec.executor_kind not in {"direct", "ptc"} or (spec.executor_kind == "ptc") != (name == "execute_code"):
                raise ValueError("invalid tool executor registration")
            if spec.receipt_policy not in {"gateway", "backend"}:
                raise ValueError("invalid tool receipt ownership")
            entries[name] = spec
        return entries

    def resolve(self, name):
        try:
            return self.entries()[name]
        except KeyError as exc:
            raise LookupError("tool unavailable or revoked") from exc
