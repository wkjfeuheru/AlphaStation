import asyncio
from dataclasses import replace
from importlib.util import find_spec

from finance_multiagent.harness.core.contracts import RunContext
from finance_multiagent.harness.core.contracts import RuntimeContext
from finance_multiagent.harness.core.contracts import ToolCall


class Journal:
    def __init__(self):
        self.rows = {}

    async def begin(self, key, signature):
        if key in self.rows:
            previous = self.rows[key]
            if previous["signature"] != signature:
                raise ValueError("idempotency conflict")
            return previous["result"] or {"status": "unknown_outcome", "error": "UNKNOWN_OUTCOME"}
        self.rows[key] = {"signature": signature, "result": None}

    async def finish(self, key, result):
        self.rows[key]["result"] = result


class Meter:
    def __init__(self, limit=10):
        self.limit, self.held, self.spent = limit, set(), set()

    async def reserve(self, context, attempt, amounts):
        if len(self.held | self.spent) >= self.limit:
            raise ValueError("budget exhausted")
        self.held.add(attempt)

    async def settle(self, context, attempt, amounts):
        self.held.remove(attempt)
        self.spent.add(attempt)

    async def unknown(self, context, attempt):
        assert attempt in self.held


def components(handler, *, read_only=True, modes=frozenset({"direct", "ptc"}), policy=None, meter=None):
    assert find_spec("finance_multiagent.harness.tools"), "unified gateway is missing"
    from finance_multiagent.harness.tools.registry import ToolSpec
    from finance_multiagent.harness.tools.gateway import ToolGateway
    from finance_multiagent.harness.capabilities.permission.manager import PermissionManager
    spec = ToolSpec("read", "read", {"type": "object", "additionalProperties": False}, handler,
                    read_only=read_only, caller_modes=modes)
    context = RuntimeContext(RunContext("w", "u", "r", "w:r", "main", allowed_tools=frozenset({"read"})))
    journal, meter = Journal(), meter or Meter()
    gateway = ToolGateway(permission=PermissionManager(policy), budget=meter, journal=journal,
                          emit=lambda event: None)
    return gateway, spec, context, journal, meter


def test_denied_resident_tool_never_reaches_handler(tmp_path):
    target = tmp_path / "written"
    gateway, spec, context, journal, meter = components(lambda args, ctx: target.write_text("called"))
    context = replace(context, run=replace(context.run, denied_tools=frozenset({"read"})))
    result = asyncio.run(gateway.invoke(spec, ToolCall(id="c", logical_id="r:c", name="read"), context))
    assert result.status == "error" and result.error == "PERMISSION_DENIED"
    assert not target.exists()
    assert not meter.held and not meter.spent


def test_committed_tool_receipt_is_reused_without_repeating_write(tmp_path):
    target = tmp_path / "calls"

    def append(args, context):
        target.write_text((target.read_text() if target.exists() else "") + "x")
        return "written"

    gateway, spec, context, journal, meter = components(append, read_only=False)
    call = ToolCall(id="c", logical_id="r:c", name="read")
    assert asyncio.run(gateway.invoke(spec, call, context)).content == "written"
    assert asyncio.run(gateway.invoke(spec, call, context)).content == "written"
    assert target.read_text() == "x"
    assert len(meter.spent) == 1


def test_unknown_write_is_not_replayed_and_reservation_is_retained(tmp_path):
    target = tmp_path / "calls"

    def uncertain(args, context):
        target.write_text((target.read_text() if target.exists() else "") + "x")
        raise TimeoutError("reply lost")

    gateway, spec, context, journal, meter = components(uncertain, read_only=False)
    call = ToolCall(id="c", logical_id="r:c", name="read")
    assert asyncio.run(gateway.invoke(spec, call, context)).status == "unknown_outcome"
    assert asyncio.run(gateway.invoke(spec, call, context)).status == "unknown_outcome"
    assert target.read_text() == "x"
    assert len(meter.held) == 1 and not meter.spent


def test_ptc_only_tool_is_hidden_from_direct_and_enforced_at_execution():
    gateway, spec, context, journal, meter = components(lambda args, ctx: "allowed", modes=frozenset({"ptc"}))
    call = ToolCall(id="c", logical_id="r:c", name="read")
    assert asyncio.run(gateway.invoke(spec, call, context)).error == "PERMISSION_DENIED"
    child = replace(context, run=replace(context.run, caller_mode="ptc"))
    assert asyncio.run(gateway.invoke(spec, call, child)).content == "allowed"


def test_ask_without_approval_service_fails_closed(tmp_path):
    target = tmp_path / "unexpected"
    gateway, spec, context, _, meter = components(lambda args, ctx: target.write_text("bad"),
                                                policy=lambda *args: "ask")
    result = asyncio.run(gateway.invoke(spec, ToolCall(id="c", logical_id="r:c", name="read"), context))
    assert result.error == "APPROVAL_REQUIRED"
    assert not target.exists() and not meter.held


def test_cached_result_is_not_returned_after_permission_revocation():
    gateway, spec, context, _, meter = components(lambda args, ctx: "private")
    call = ToolCall(id="c", logical_id="r:c", name="read")
    assert asyncio.run(gateway.invoke(spec, call, context)).content == "private"
    revoked = replace(context, run=replace(context.run, allowed_tools=frozenset()))
    assert asyncio.run(gateway.invoke(spec, call, revoked)).error == "PERMISSION_DENIED"


def test_read_retry_is_reauthorized_before_another_request():
    allowed = [True]
    calls = []

    def read(args, ctx):
        calls.append(1)
        allowed[0] = False
        raise TimeoutError("transient read timeout")

    gateway, spec, context, _, meter = components(read, policy=lambda *args: "allow" if allowed[0] else "deny")
    result = asyncio.run(gateway.invoke(spec, ToolCall(id="c", logical_id="r:c", name="read"), context))
    assert result.error == "PERMISSION_DENIED"
    assert calls == [1]
