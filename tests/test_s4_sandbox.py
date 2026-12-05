import pytest
from pydantic import ValidationError


def test_stage_specs_reject_unsafe_paths_and_implicit_tools():
    from finance_multiagent.execution.sandbox.sandbox_contract import Program

    program = Program(code="export default async () => ({summary:'ok'})",
                      tools=["python.execute"], required_outputs=["out.csv"])
    assert program.slots == 2
    for name in ("../data.json", "/tmp/data", "q\\path", "result.json"):
        with pytest.raises(ValidationError):
            Program(code=program.code, required_outputs=[name])
    with pytest.raises(ValidationError):
        Program(code=program.code, tools=["unknown"], network=True)
    with pytest.raises(ValidationError):
        Program(code=program.code, tools=["python.execute", "python.execute"])


def test_call_frame_carries_identity_but_cannot_declare_permissions():
    from finance_multiagent.execution.sandbox.sandbox_contract import CallFrame

    raw = {"protocol_version":1,"stage_id":"137e72e1-333d-4a3c-9d89-10843a5c180f",
           "request_id":"prices.A","call_seq":1,"tool_ref":"fixture::quote","schema_version":"sha256:abc","arguments":{}}
    assert CallFrame.model_validate(raw).request_id == "prices.A"
    for extra in ({"workspace_id":"forged"}, {"permissions":["*"]}, {"call_seq":0}, {"protocol_version":2}):
        with pytest.raises(ValidationError):
            CallFrame.model_validate({**raw, **extra})


def test_nested_compute_uses_remaining_outer_wall_clock():
    from finance_multiagent.execution.sandbox.sandbox_contract import policy

    assert policy("javascript").seconds == 120
    assert policy("python").memory == 2 * 1024**3
    assert policy("python", remaining=19.5).seconds == 19.5
