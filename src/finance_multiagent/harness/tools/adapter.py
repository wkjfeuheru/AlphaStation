"""Wrap trusted tool definitions without discarding their execution policies."""

class CallableTool:
    def __init__(self, name, description, schema, invoke, *, emits_own_result=False, receipt_policy=None,
                 qualified_name=None, trusted_spec=None):
        from .registry import model_name
        if trusted_spec is not None:
            if (model_name(name) != model_name(trusted_spec.name) or description != trusted_spec.description
                    or schema != trusted_spec.schema or receipt_policy not in (None, trusted_spec.receipt_policy)
                    or qualified_name not in (None, trusted_spec.name)):
                raise ValueError("tool adapter conflicts with trusted definition")
            qualified_name, receipt_policy = trusted_spec.name, trusted_spec.receipt_policy
        self.name = name
        self.qualified_name = qualified_name or name
        self.description = description
        self.schema = schema
        self.invoke = invoke
        self.emits_own_result = emits_own_result
        self.receipt_policy = receipt_policy or "gateway"
        self.trusted_spec = trusted_spec

    def call_with_fields(self, **kwargs):
        from finance_multiagent.harness.capabilities.telemetry.service import traced_invoke

        return traced_invoke(self, kwargs)


def adapt_workspace(service):
    from .workspace import tool_specs
    def convert(spec):
        return CallableTool(spec.name, spec.description, spec.schema,
                            lambda args: spec.handler(args, None), trusted_spec=spec)
    return [convert(spec) for spec in tool_specs(service)]


import json
from ...shared.errors import DomainError

class ToolOperations:
    """Existing control tools own the DB transaction; refresh them for each call."""
    def __init__(self, source, skill_validator=None):
        self.source, self.skill_validator = source, skill_validator

    def invoke(self, name, args):
        selected = next((tool for tool in self.source() if tool.name == name), None)
        if selected is None:
            raise DomainError("permission_denied", "能力工具已撤回")
        value = selected.call_with_fields(**args)
        value = json.loads(value) if isinstance(value, str) else value
        if isinstance(value, dict) and value.get("error"):
            raise DomainError(value["error"], value.get("message", "能力调用失败"))
        return value

    def validate_skill(self, name, fingerprint):
        if self.skill_validator is not None:
            return self.skill_validator(name, fingerprint)
        return self.invoke("skill_load", {"name": name, "fingerprint": fingerprint})

    def update(self, args, context):
        return self.invoke("write_todos", args)

    def dispatch(self, args, context):
        return self.invoke("agent_dispatch", args)

    def wait(self, args, context):
        return self.invoke("agent_wait", args)

