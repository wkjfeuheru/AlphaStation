"""Shared sandbox observation and recovery policy, independent of database and provider."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import sleep
import json
from finance_multiagent.harness.ports.sandbox import MAX_INFLIGHT, CallFrame
from finance_multiagent.shared.clock import now
from finance_multiagent.shared.errors import DomainError, require


_RESEARCH_HINTS = {
    'stock_required': 'input.symbols 是字符串数组。用 await research.map(input.symbols, async s => ...) 获取 stock 对象。',
    'invalid_data_access': '检查 map 的输入。await s.read("prices") 直接返回数组，使用 prices.map，无需 .data。',
    'invalid_research_row': '请将完整行数组传给 research.result，回调中直接 return s.metrics(values, missing)。',
    'nested_metrics': 's.metrics 已返回完整行，直接返回它，不要再包一层 metrics。',
    'invalid_rank_metric': '检查排名键是否存在于每行 metrics，排名值必须是有限数字或 null。',
    'invalid_rank_direction': '排名方向只能是 asc 或 desc。',
    'unawaited_calculation': '先 await research.calculate 或 await s.calculate，再读取返回对象的字段。',
}

@dataclass(frozen=True)
class ProgramSnapshot:
    id: object
    language: str
    deadline: datetime | None
    status: str
    result: object

def drive(row, *, broker, authorize, answer, drain=False):
    pool = ThreadPoolExecutor(max_workers=MAX_INFLIGHT, thread_name_prefix="ptc-tool") if row.language == "javascript" else None
    pending = {}
    idle_delay = .01
    try:
        while True:
            authorize(row)
            observed = broker.inspect(row.id)
            require(observed, "sandbox_interrupted", "沙箱运行记录已中断")
            if observed["status"] == "exited":
                if observed.get("error"):
                    from finance_multiagent.harness.ports.sandbox import ProgramDiagnostic
                    diagnostic = observed.get('diagnostic')
                    detail = ProgramDiagnostic.model_validate(diagnostic).model_dump() if diagnostic else None
                    message = '沙箱程序未成功结束'
                    if detail:
                        message += ': ' + json.dumps(detail, ensure_ascii=False)
                        if detail['code'] in _RESEARCH_HINTS:
                            message += ' ' + _RESEARCH_HINTS[detail['code']]
                        elif detail['kind'] == 'ReferenceError':
                            message += '; 检查变量及入口 export default async function({tools,input})'
                        elif detail['code'] == 'invalid_argument':
                            message += '; 检查该工具的参数契约，不要原样重试'
                        elif detail['code'] == 'result_contract_invalid':
                            message += '; 沙箱结果 summary 必须是字符串；业务对象使用 {summary: JSON.stringify(result), missing: []}，不要添加额外字段'
                    raise DomainError(observed["error"], message, details=detail)
                require(not pending, "unknown_call", "阶段结束时仍有未结算工具调用")
                return observed
            require(now() < row.deadline + timedelta(seconds=2), "sandbox_timeout", "沙箱执行时限已到")
            progressed = False
            for raw in observed.get("calls", ()):
                frame = CallFrame.model_validate(raw)
                if frame.request_id not in pending:
                    pending[frame.request_id] = pool.submit(answer, frame)
                    progressed = True
            replied = False
            for ident, future in list(pending.items()):
                if future.done():
                    response = future.result()
                    broker.request("POST", f"executions/{row.id}/calls/{ident}", payload=response)
                    del pending[ident]
                    replied = True
            if progressed or replied:
                idle_delay = .01
            if replied:
                continue
            if pending:
                # Wake as soon as a tool completes; bounded timeout retains
                # authorization/deadline checks and discovers new incoming calls.
                wait(pending.values(), timeout=.15, return_when=FIRST_COMPLETED)
            else:
                sleep(idle_delay)
                idle_delay = min(.15, idle_delay * 2)
    finally:
        if pool:
            pool.shutdown(wait=drain, cancel_futures=True)


class ProgramLifecycle:
    def __init__(self, operations, broker):
        self.operations, self.broker = operations, broker

    def execute(self, row_id):
        row = None
        captured = False
        try:
            row = self.operations.launch()
            if row.status == "succeeded":
                return row.result
            captured = row.status == "export_pending"
            snapshot = self.broker.inspect(row.id) if captured else self.operations.drive()
            require(snapshot and snapshot.get("result"), "sandbox_export_pending", "必要产物待恢复")
            captured = True
            if row.language == "javascript":
                child = self.operations.pending_child()
                if child is not None:
                    if child == "sandbox_output_missing":
                        raise DomainError("sandbox_output_missing", "嵌套 Python 未生成必要产物")
                    captured = False
                    raise DomainError("sandbox_nested_export_pending", "嵌套产物待恢复后重新编排")
            return self.operations.publish(snapshot)
        except DomainError as exc:
            try:
                if not captured:
                    self.broker.stop(row_id)
            except DomainError:
                raise DomainError("sandbox_stop_unconfirmed", "沙箱终止尚待核查") from exc
            changed = self.operations.failure(row_id, exc, captured)
            if changed != exc.code:
                raise DomainError(changed, "必要产物待保存", retryable=True) from exc
            if not captured:
                self.operations.release(row_id)
            raise
