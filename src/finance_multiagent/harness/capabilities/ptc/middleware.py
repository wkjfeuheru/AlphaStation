"""Expose program execution; the injected runtime owns sandbox lifecycle."""
import json
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ...core.middleware import BaseMiddleware
from ...tools.registry import ToolSpec
from ...core.contracts import ToolResult
from ...core.completion import parse_result
from ...ports.sandbox import MAX_INFLIGHT
from .delivery import ResearchCapture, assemble, verify_delivery


RESEARCH_HELP = (
    'One JS body. input.symbols is string[]. Only research.map supplies stock objects. '
    'Use const rows=await research.map(input.symbols,async s=>{const d=await s.read("financials",["revenue"]); '
    'const m=await s.calculate("growth",["2023","2024","2025"].map(y=>d[y].revenue));return s.metrics(m,[])}); '
    'return research.result(rows,{rank:"cagr:desc"}); Adapt operations and fields to the task. '
    's.symbol is the code. await s.read(dataset,optionalFields) returns data directly, no .data. '
    'const {market,financials}=await s.read(["market","financials"]) reads independent datasets. '
    'await s.calculate(operation,values) returns an object. For ratios and aggregates read .value AFTER await, '
    'e.g. const {value}=await research.calculate("median",values). '
    's.metrics(metrics,missing=[]) returns the COMPLETE row with evidence. Never nest it under metrics. '
    'research.rank(rows,keyOrRowFunction,"asc"|"desc") returns symbols, null last. '
    'research.result(rows,{ranking,selected,summary}) or {rank:"field:asc",select:r=>r.metrics.x>0,summary}; '
    'omit unused options. SDK handles ordering, task_id, period, and sources. '
    f'At most {MAX_INFLIGHT} concurrent calls. Respect data dependencies, do not return debug fields. '
    'Use execute_code alone. Complete results are delivered automatically.')


class ExecuteCode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=62000)
    tools: list[str] = Field(default_factory=list, max_length=32)
    input_refs: list[str] = Field(default_factory=list, max_length=32)
    required_outputs: list[str] = Field(default_factory=list, max_length=16)
    parameters: dict = Field(default_factory=dict, description='Passed to the entry function as input. Read input.symbols, not parameters.symbols or input.parameters.')
    assumptions: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("tools")
    @classmethod
    def no_recursive_calls(cls, names):
        if len(names) != len(set(names)) or set(names) & {"execute_code", "task", "task_wait", "agent_dispatch", "agent_wait"}:
            raise ValueError("recursive or duplicate program tool grants")
        return names


class FinalExecuteCode(ExecuteCode):
    final: bool = Field(default=False, description='Request an explicit validation error for an incomplete result. Complete schema-valid results are delivered automatically; use as the only tool call in this round.')


def can_repair_result(request):
    """Require a complete, paired program result in the already authorized model context."""
    if request.response_schema is None or len(request.messages) < 2:
        return False
    assistant, result = request.messages[-2:]
    calls = assistant.get("tool_calls") or []
    if (assistant.get("role") != "assistant" or len(calls) != 1 or calls[0].get("name") != "execute_code"
            or result.get("role") != "tool" or not result.get("tool_call_id")
            or calls[0].get("id") != result["tool_call_id"]):
        return False
    try:
        value = json.loads(result["content"])
    except (KeyError, TypeError, ValueError):
        return False
    return (isinstance(value, dict) and value.get("status", "ok") == "ok"
            and not any(value.get(k) for k in ("error", "missing", "needs_planning", "artifact_ref"))
            and isinstance(value.get("summary"), str) and bool(value["summary"].strip()))


class PTCMiddleware(BaseMiddleware):
    name = "ptc"

    def __init__(self, runtime, *, completion_schema=None):
        self.runtime = runtime
        self.completion_schema = completion_schema
        model = FinalExecuteCode if completion_schema is not None else ExecuteCode
        research = completion_schema is not None and getattr(runtime, 'research_task', None) is not None
        self.tools = (ToolSpec("execute_code", RESEARCH_HELP if research else
            "Run JavaScript in the isolated sandbox. Use await tools.call(name, arguments, uniqueRequestId); "
            "return tools.result(businessResult); the SDK builds the result envelope. "
            "Legacy {summary: JSON.stringify(businessResult), missing: []} is supported. summary is a string, not an object. "
            "Do not return business fields, debug, or extra fields beside the sandbox envelope. "
            "Declare required tools and input references. "
            "Use a code body, or export default async function({tools,input,materials,output}) {...}; tools is not global. "
            f"At most {MAX_INFLIGHT} tool calls may be in flight across this entire program; respect lower tool-specific limits. "
            f"Use await tools.mapLimit(items, async (item,index)=>{{...}}, {MAX_INFLIGHT}) for independent work. "
            "Parallelize both reads AND calculations when inputs are ready and calls have no data dependency, "
            "required order, or conflicting writes to shared state. For example, compute per-symbol ratios/PE "
            "in mapLimit after fetching inputs; do not use a sequential for-await loop for independent calculations. "
            "Within one item's dependency chain, await the read before its calculation. For conditional research, "
            "compute the predicate first, then fetch additional data only for qualifying items. "
            "Await all required results before median, ranking, or other cross-item aggregation. "
            "Use one bounded work queue; do not nest mapLimit or fan out Promise.all inside its callbacks. "
            "Flatten independent work into that queue or use successive bounded stages. Keep result ordering "
            "deterministic and request IDs unique. Do not parallelize dependent calls or conflicting writes. "
            "Reuse fetched data inside the program; "
            "return concise computed results and source references. Large output goes to required_outputs. "
            + ("A complete result matching the final output schema is automatically delivered, regardless of final. "
               "Include source references and required ordering; use execute_code as the only tool call in the round. "
               "Partial results must use missing or needs_planning to identify unfinished work. "
               "Reuse returned computed_result for formatting repairs; do not rerun successful business calls. " if completion_schema is not None else ''),
            model.model_json_schema(), self.execute, executor_kind="ptc", resource_policy="application", receipt_policy="backend"),)

    async def check_delivery(self, state, context):
        if getattr(self.runtime, 'research_task', None) is not None:
            return verify_delivery(state, context, self.runtime.tools.specs())

    def execute(self, arguments, context):
        model = FinalExecuteCode if self.completion_schema is not None else ExecuteCode
        request = model.model_validate(arguments)
        final = getattr(request, 'final', False)
        execution = ExecuteCode.model_validate(request.model_dump(exclude={'final'}))
        result = self.runtime.execute(execution, context)
        capture = result if isinstance(result, ResearchCapture) else None
        if capture is not None:
            result = capture.envelope
        if self.completion_schema is None:
            return result
        try:
            if not isinstance(result, dict) or result.get('needs_planning') or result.get('missing'):
                raise ValueError('program result is not ready for final delivery')
            if capture is not None:
                value, repairs = assemble(result.get('summary'), self.completion_schema, capture.references)
                cleaned = {**result, 'summary':json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',',':'))}
                receipt = {'repairs': repairs, 'contracts': capture.contracts,
                           'references': {s: sorted(refs) for s, refs in capture.references.items()}}
                return ToolResult(content=cleaned, completion=value, state_delta={'ptc': receipt})
            value = parse_result(result.get('summary'), self.completion_schema)
        except (ValueError, TypeError) as error:
            if not final and (capture is None or not isinstance(result, dict)
                              or result.get('needs_planning') or result.get('missing')):
                return result
            return ToolResult(status='error', error='program_result_invalid', content={
                'message': str(error), 'computed_result': result,
                'hint': 'Reuse this computation to repair the final JSON; do not repeat successful business calls. Preserve evidence and task ordering.'})
        return ToolResult(content=result, completion=value)
