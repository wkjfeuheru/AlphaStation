"""Provider-neutral program inputs, results and sandbox backend contract."""
from typing import Annotated, Literal, Protocol
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator

LANGUAGES = Literal["javascript", "python", "bash"]
PROTOCOL_VERSION = 1
CALL_BYTES = 64 * 1024
RESULT_BYTES = 8 * 1024 * 1024
OUTPUT_BYTES = 6 * 1024 * 1024
# Base64 and envelope overhead are checked separately on the wire.
FRAME_BYTES = 12 * 1024 * 1024
INPUT_BYTES = 8 * 1024 * 1024
MAX_INFLIGHT = 10
MAX_CALLS = 50
MAX_SUMMARY = 8000
MAX_QUEUE_SECONDS = 300
PYTHON_TOOL = "python.execute"
BASH_TOOL = "bash"
FileName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")]
ToolName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,159}$")]
Ref = Annotated[str, Field(min_length=8, max_length=100)]
RequestId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,95}$")]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResultIssue(StrictModel):
    path: str = Field(max_length=128)
    error: str = Field(max_length=64, pattern=r'^[a-z0-9_]+$')
    expected: str = Field(max_length=120)


class ProgramDiagnostic(StrictModel):
    kind: Literal['Error', 'ReferenceError', 'TypeError', 'SyntaxError', 'RangeError', 'ValidationError']
    code: Literal['invalid_argument', 'permission_denied', 'tool_concurrency', 'request_id_required',
                  'duplicate_inflight_request', 'sandbox_disconnected', 'invalid_concurrency',
                  'tool_failed', 'program_exception', 'result_contract_invalid',
                  'invalid_research_row', 'nested_metrics', 'invalid_rank_metric', 'invalid_rank_direction',
                  'unawaited_calculation', 'stock_required', 'invalid_data_access']
    line: int | None = Field(default=None, ge=1, le=100000)
    tool: ToolName | None = None
    request_id: RequestId | None = None
    issues: list[ResultIssue] = Field(default_factory=list, max_length=8)




class BashResult(StrictModel):
    summary: str = Field(min_length=1, max_length=8000)
    exit_code: int
    stdout: str = Field(max_length=32000)
    stderr: str = Field(max_length=32000)
    stdout_truncated: bool
    stderr_truncated: bool
    timed_out: bool = False


class PythonProgram(StrictModel):
    code: str = Field(min_length=1, max_length=65000)
    parameters: dict = Field(default_factory=dict, max_length=64)
    assumptions: list[Annotated[str, Field(max_length=500)]] = Field(default_factory=list, max_length=24)
    input_refs: list[Ref] = Field(default_factory=list, max_length=16)
    required_outputs: list[FileName] = Field(default_factory=list, max_length=16)

    def fingerprint_fields(self):
        fields = self.model_dump()
        for key in ("assumptions","parameters"):
            if not fields[key]:
                fields.pop(key)
        return fields

    @field_validator("parameters")
    @classmethod
    def bounded_parameters(cls, values):
        import json
        if len(json.dumps(values,allow_nan=False,ensure_ascii=False).encode()) > CALL_BYTES:
            raise ValueError("parameters exceed the call size limit")
        return values

    @field_validator("required_outputs")
    @classmethod
    def admissible_names(cls, values):
        if "result.json" in values or len(set(values)) != len(values):
            raise ValueError("output names must be unique and cannot contain result.json")
        return values


class Program(PythonProgram):
    tools: list[ToolName] = Field(default_factory=list, max_length=32)

    @field_validator("tools")
    @classmethod
    def distinct_tools(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("tool grants must be unique")
        return values

    @property
    def slots(self):
        return 1 + int(PYTHON_TOOL in self.tools or BASH_TOOL in self.tools)


class CallFrame(StrictModel):
    protocol_version: Literal[1]
    request_id: RequestId
    stage_id: UUID
    call_seq: int = Field(ge=1, le=10_000, strict=True)
    tool_ref: ToolName
    schema_version: str = Field(min_length=1, max_length=80)
    arguments: dict


class Result(StrictModel):
    summary: str = Field(min_length=1, max_length=MAX_SUMMARY)
    missing: list[Annotated[str, Field(max_length=300)]] = Field(default_factory=list, max_length=20)
    needs_planning: str | None = Field(default=None, max_length=500)



class SandboxBackend(Protocol):
    def request(self, method, resource, *, payload=None, missing=False, binary=False): ...
    def images(self) -> dict[str, str]: ...
    def close(self) -> None: ...
