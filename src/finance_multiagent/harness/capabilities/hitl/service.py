"""Durable approval policy, independent of the model loop and storage provider."""
import asyncio
import hashlib
import json

from finance_multiagent.harness.core.contracts import ToolResult


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


class ApprovalService:
    def __init__(self, repository):
        self.repository = repository

    async def authorize(self, context, spec, call):
        if context.run.caller_mode == "ptc":
            return ToolResult(status="error", error="APPROVAL_REQUIRES_DIRECT")
        key = fingerprint([context.run.workspace_id, context.run.user_id, context.run.namespace, call.logical_id])
        signature = fingerprint([spec.fingerprint, call.arguments, context.run.policy_version])
        row = await asyncio.to_thread(self.repository.request, context, spec, call, key, signature)
        if row.status == "approved":
            return None
        if row.status == "pending":
            return ToolResult(status="waiting", wait_ref="tool-approval:" + str(row.id))
        return ToolResult(status="error", error="APPROVAL_" + row.status.upper())
