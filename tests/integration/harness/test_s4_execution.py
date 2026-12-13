"""Exercise the actual Docker Broker and gateways against isolated stores."""
from datetime import timedelta
import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import select, text


pytestmark = pytest.mark.skipif(os.getenv("FMA_S4_TEST") != "1", reason="requires isolated S4 Docker Broker")


def test_execute_code_runs_under_root_without_creating_task_and_reuses_receipt(factory, planned):
    from finance_multiagent.harness.runtime.invocations import tool_call_id
    from finance_multiagent.harness.capabilities.ptc.middleware import PTCMiddleware
    from finance_multiagent.harness.core.contracts import RunContext
    from finance_multiagent.harness.core.contracts import RuntimeContext
    from finance_multiagent.composition.agents import program_runtime
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.application.research import root_state as root_execution
    from finance_multiagent.application.compat.profiles import from_legacy
    from finance_multiagent.infrastructure.persistence.models.models import Task
    from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
    services()
    with factory() as session:
        plan = root_execution.locked(session, planned)
        plan.root_spec = {**plan.root_spec, "harness_profile": from_legacy("ptc").to_dict()}
        owner = root_execution.claim(session, planned)
        context = RuntimeContext(RunContext(workspace_id=str(plan.workspace_id), user_id=plan.root_spec["initiator_id"],
            run_id=str(owner["run_id"]), namespace=f"program-test:{planned}", role="main", allowed_tools={"execute_code"}))
        session.commit()
    owner_marker = ROOT_OWNER.set(owner)
    marker = tool_call_id.set("program-call-1")
    try:
        middleware = PTCMiddleware(program_runtime(owner))
        args = {"tools": ["write", "read"], "code": """
          await tools.call('write', {path: 'result.txt', content: '42'}, 'write.once');
          const value = await tools.call('read', {path: 'result.txt'}, 'read.once');
          return {summary: JSON.stringify(value)};
        """}
        result = middleware.execute(args, context)
        assert "42" in result["summary"]
        assert middleware.execute(args, context) == result
        with factory() as session:
            assert not list(session.scalars(select(Task).where(Task.plan_id == planned)))
            calls = list(session.scalars(select(ToolInvocation).where(ToolInvocation.plan_id == planned)))
            assert len(calls) == 3
            assert all(call.status == "succeeded" and call.plan_run_id == owner["run_id"] for call in calls)
            plan = root_execution.locked(session, planned)
            plan.root_spec = {**plan.root_spec, "harness_profile": from_legacy("direct").to_dict()}
            session.commit()
        from finance_multiagent.shared.errors import DomainError
        with pytest.raises(DomainError, match="程序执行"):
            middleware.execute(args, context)
    finally:
        tool_call_id.reset(marker)
        ROOT_OWNER.reset(owner_marker)


def services():
    from finance_multiagent.infrastructure.storage.objects import bucket_name
    from finance_multiagent.infrastructure.storage.objects import object_store
    from finance_multiagent.application.runtime import sandbox
    images = sandbox().images
    assert {"javascript", "python", "bash"} <= set(images())
    storage = object_store()
    if not storage.bucket_exists(bucket_name()):
        storage.make_bucket(bucket_name())


def prepare(factory, planned, code, *, mode="ptc", tools=(), files=(), arguments=None, parameters=None, assumptions=()):
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import root_state as root_execution
    from finance_multiagent.application.research import planning as dynamic_plan
    services()
    with factory() as s:
        p = root_execution.locked(s, planned)
        p.execution_mode = mode
        from finance_multiagent.application.compat.profiles import from_legacy
        p.root_spec = {**p.root_spec, "harness_profile": from_legacy(mode).to_dict()}
        owner = root_execution.claim(s, planned)
        dynamic_plan.write_todos(s, owner, {"request_id":"ptc","base_version":1,"reason":"验证程序阶段",
            "add":[{"key":"batch","kind":"ptc","objective":"处理样本","arguments":arguments or {},
                    "program":{"code":code,"parameters":parameters or {},"assumptions":list(assumptions),
                               "tools":list(tools),"required_outputs":list(files)}}]})
        items = branch_runtime.claim(s, planned, capacity=1)
        s.commit()
        return owner, items


def output(factory, owner):
    from finance_multiagent.infrastructure.persistence.models.models import Task
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    with factory() as s:
        task = s.get(Task, owner["task_id"])
        run = s.get(TaskRun, task.current_task_run_id)
        return task.status, task.waiting_reason, (run.output_ports or {}).get("result")


@pytest.fixture
def quote(factory, planned, monkeypatch):
    from finance_multiagent.application.research.execution import REGISTRY
    tool = "iwencai::query_market_data"
    monkeypatch.setenv("FMA_S4_READ_TOOLS", tool)
    ident = uuid4()
    schema = [{"name":"query_market_data","description":"sample quote","input_schema":{"type":"object",
              "properties":{"symbol":{"type":"string"}},"required":["symbol"],"additionalProperties":False}}]
    with factory() as s:
        s.execute(text("""INSERT INTO connectors(id,name,display_name,kind,transport,endpoint,
            discovered_tools,enabled_tools,created_by) VALUES
            (:id,'iwencai','S4 fixture','mcp','streamable_http','http://s4-fixture.invalid/mcp',
             CAST(:schema AS jsonb),'["query_market_data"]','test')"""),
            {"id":ident, "schema":json.dumps(schema)})
        from integration.source_policy_fixture import authorize_fixture
        authorize_fixture(s, monkeypatch, planned, "iwencai", "query_market_data")
        s.commit()
    seen = []

    def sample(connector, action, arguments):
        seen.append(arguments["symbol"])
        return {"datas":[{"price": 4 if arguments["symbol"] == "A" else 6}], "price": 4 if arguments["symbol"] == "A" else 6, "rows": list(range(1800))}

    monkeypatch.setattr(REGISTRY, "_upstream", sample)
    try:
        yield tool, seen
    finally:
        with factory() as s:
            s.execute(text("DELETE FROM connectors WHERE id=:id"), {"id":ident})
            s.commit()


def test_ptc_executes_parallel_tools_and_replays_only_committed_results(factory, planned, quote):
    from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
    from finance_multiagent.infrastructure.persistence.models.models import Artifact
    from finance_multiagent.infrastructure.persistence.models.models import ProvenanceRecord
    from finance_multiagent.shared.ids import decode_id
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.runtime import sandbox as sandbox_client
    from finance_multiagent.application.research import admission as research_admission
    from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
    from finance_multiagent.infrastructure.persistence.models.models import Plan

    tool, seen = quote
    code = """import {writeFile} from 'node:fs/promises';
export default async ({input, tools, output}) => {
  const rows = await Promise.all(input.symbols.map(symbol =>
    tools.call('iwencai::query_market_data', {symbol}, 'quote.'+symbol)));
  const replay = await tools.call('iwencai::query_market_data', {symbol:'A'}, 'quote.A');
  if (replay.provenance_id !== rows[0].provenance_id || rows[0].data.rows.length !== 1800) throw Error('bad receipt');
  const sum = rows.reduce((value, item)=>value+item.data.price, 0);
  await writeFile(output+'/prices.csv', 'sum\\n'+sum);
  return {summary:'合计 '+sum};
}"""
    _, [item] = prepare(factory, planned, code, tools=[tool], files=["prices.csv"], arguments={"symbols":["A","B"]})
    with factory() as s:
        modes, _ = research_admission.capabilities(s, s.get(Plan, planned))
        assert modes == {"direct", "planning", "ptc", "hybrid"}
    branch_runtime.dispatch(item)
    status, reason, result = output(factory, item)
    assert status == "SUCCEEDED", (status, reason)
    assert result["summary"] == "合计 10" and len(result["provenance_ids"]) == 2
    assert sorted(seen) == ["A","B"]
    assert sandbox_client().inspect(item["sandbox_id"]) is None
    with factory() as s:
        calls = list(s.scalars(select(ToolInvocation).where(ToolInvocation.task_run_id == item["run_id"])))
        assert len(calls) == 2 and all(c.status == "succeeded" for c in calls)
        for call in calls:
            record = s.get(ProvenanceRecord, decode_id("prv",call.provenance_ids[0]))
            assert record.invocation_id == call.id and record.task_run_id == item["run_id"]
        artifact = s.get(Artifact, decode_id("art",result["artifact_refs"][0]["artifact_id"]))
        assert read_artifact(artifact) == b"sum\n10"


def test_terminal_cleanup_survives_broker_failure(factory, planned, monkeypatch):
    from finance_multiagent.shared.errors import DomainError
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.runtime import sandbox as sandbox_client
    from finance_multiagent.application.workspaces import cleanup as storage_recovery

    _, [item] = prepare(factory, planned, "export default async () => ({summary:'完成'});")
    target = item["sandbox_id"]
    with monkeypatch.context() as patch:
        def offline(_):
            raise DomainError("sandbox_unavailable", "temporary")
        patch.setattr(sandbox_client(), "release", offline)
        branch_runtime.dispatch(item)
        assert output(factory, item)[0] == "SUCCEEDED"
        assert sandbox_client().inspect(target)["status"] == "exited"
    with factory.begin() as s:
        assert s.execute(text("""UPDATE storage_reclamations SET due_at='2000-01-01'
            WHERE kind='sandbox' AND target_id=:id"""), {"id":target}).rowcount == 1
    with factory() as s:
        assert storage_recovery.process_one(s)
    assert sandbox_client().inspect(target) is None


def test_hybrid_stage_can_launch_bash_with_python(factory, planned):
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import orchestration as planning_runtime

    python = """import json, pandas as pd
from pathlib import Path
numbers = pd.Series([100, 120, 145])
print(int(numbers.sum()))
"""
    code = """export default async ({tools}) => {
  const result = await tools.call('bash', {command: """+json.dumps("python - <<'PY'\n" + python + "\nPY")+"""}, 'sum.01');
  return {summary:'Python 合计 '+result.stdout.trim()};
}"""
    _, [item] = prepare(factory, planned, code, mode="hybrid", tools=["bash"])
    branch_runtime.dispatch(item)
    status, reason, result = output(factory, item)
    assert status == "SUCCEEDED", (status, reason)
    assert result["summary"] == "Python 合计 365"
    with factory() as s:
        plan = s.get(Plan, planned)
        assert plan.execution_mode == "hybrid"
        assert planning_runtime.observations(s, plan)["tasks"][0]["result"]["result"]["summary"] == result["summary"]
        rows = list(s.scalars(select(SandboxExecution).where(SandboxExecution.task_id == item["task_id"])))
        js = next(r for r in rows if r.language == "javascript")
        from finance_multiagent.infrastructure.persistence.models.core_tools import WorkspaceToolCall
        child = s.scalar(select(WorkspaceToolCall).where(WorkspaceToolCall.state["parent_execution_id"].astext == str(js.id)))
        assert child.tool == "bash" and js.slots == 2
        assert child.status == "succeeded" and child.result["exit_code"] == 0


def test_export_recovery_reuses_captured_stage_after_new_task_run(factory, planned, monkeypatch):
    from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import programs as ptc_runtime
    from finance_multiagent.shared.clock import now

    code = """import {writeFile} from 'node:fs/promises';
export default async ({output}) => {
  await writeFile(output+'/table.csv', 'a,b\\n1,2');
  return {summary:'可恢复产物'};
}"""
    _, [first] = prepare(factory, planned, code, files=["table.csv"])
    original = ptc_runtime.store.write_outputs
    monkeypatch.setattr(ptc_runtime.store, "write_outputs", lambda *_: (_ for _ in ()).throw(OSError("store offline")))
    branch_runtime.dispatch(first)
    assert output(factory, first)[:2] == ("WAITING","sandbox_export_pending")
    with factory() as s:
        row = s.get(SandboxExecution, first["sandbox_id"])
        assert row.status == "export_pending"
        row.retry_after = now()-timedelta(seconds=1)
        s.commit()
    monkeypatch.setattr(ptc_runtime.store, "write_outputs", original)
    with factory() as s:
        second, = branch_runtime.claim(s, planned, capacity=1)
        s.commit()
    assert first["run_id"] != second["run_id"] and first["sandbox_id"] == second["sandbox_id"]
    branch_runtime.dispatch(second)
    assert output(factory, second)[2]["summary"] == "可恢复产物"


def test_docker_stops_busy_loop_and_records_timeout(factory, planned, monkeypatch):
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import programs as ptc_runtime
    from finance_multiagent.application.runtime import sandbox as sandbox_client
    from finance_multiagent.infrastructure.sandbox.wire import policy

    monkeypatch.setattr(ptc_runtime, "policy", lambda lang: policy(lang, remaining=4))
    _, [item] = prepare(factory, planned, "export default async () => {while (true) {}}")
    branch_runtime.dispatch(item)
    assert output(factory, item)[:2] == ("FAILED",None)
    assert sandbox_client().inspect(item["sandbox_id"]) is None
    from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
    with factory() as s:
        assert s.get(SandboxExecution, item["sandbox_id"]).error == "sandbox_timeout"


def test_cancelling_running_stage_stops_container_before_task_cancels(factory, planned):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import planning as dynamic_plan
    from finance_multiagent.application.runtime import sandbox as sandbox_client

    _, [item] = prepare(factory, planned, "export default async () => {while (true) {}}")
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(branch_runtime.dispatch, item)
        observed = None
        try:
            deadline = monotonic() + 10
            while monotonic() < deadline:
                observed = sandbox_client().inspect(item["sandbox_id"])
                if observed and observed["status"] == "running":
                    break
                sleep(.15)
            assert observed and observed["status"] == "running"
        finally:
            with factory() as s:
                dynamic_plan.cancel_branch(s, planned, item["task_id"], reason="测试取消运行中的程序")
                s.commit()
        future.result(timeout=12)
    assert output(factory, item) == ("CANCELLED",None,None)
    assert sandbox_client().inspect(item["sandbox_id"]) is None
    with factory() as s:
        assert s.get(SandboxExecution, item["sandbox_id"]).status == "cancelled"


def test_direct_quantitative_role_executes_bash_with_task_budget(factory, planned, monkeypatch):
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import root_state as root_execution
    from finance_multiagent.application.research import subagent_worker as subagent_runtime
    from finance_multiagent.application.research import delegation as subagents
    from finance_multiagent.harness.runtime.invocations import tool_call_id
    services()

    def model(**kwargs):
        tools = {tool.name: tool for tool in kwargs["tools"]}
        names = json.loads(tools["tool_search"].invoke({}))
        assert {n["name"] for n in names} == {"bash"}
        token = tool_call_id.set("sample-compute")
        try:
            result = json.loads(tools["bash"].invoke({"command": "python -c \"print(10)\""}))
        finally:
            tool_call_id.reset(token)
        assert result["stdout"].strip() == "10" and result["calculation_ref"], result
        return json.dumps({"summary":"合计 " + result["stdout"].strip()}), {}, None

    monkeypatch.setattr(subagent_runtime, "run_agent", model)
    with factory() as s:
        root = root_execution.claim(s, planned)
        subagents.dispatch(s, root, {"role_id":"quantitative_analyst","base_version":1,"goal":"计算总额",
                          "task_grant":{"tools":["bash"],"skills":[]}}, request_id="quant")
        item, = branch_runtime.claim(s, planned, capacity=1)
        s.commit()
    branch_runtime.dispatch(item)
    result = output(factory, item)[2]
    assert result["summary"] == "合计 10"
    from finance_multiagent.application.api.knowledge import calculation
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.application.accounts.auth import actor_id
    from uuid import UUID
    with factory() as session:
        plan = session.get(Plan, planned)
        marker = actor_id.set(UUID(plan.root_spec["initiator_id"]))
        try:
            details = calculation(result["calculation_refs"][0], None, session)
            assert details["language"] == "bash" and details["environment"]
            assert details["code_ref"]["command"] == 'python -c "print(10)"'
        finally:
            actor_id.reset(marker)
    from finance_multiagent.infrastructure.persistence.models.execution import BudgetAccount
    with factory() as s:
        assert s.get(BudgetAccount,(planned,"tool_calls")).spent == 1


def test_unknown_external_call_prevents_stage_completion(factory, planned, quote, monkeypatch):
    from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research.execution import REGISTRY
    from finance_multiagent.shared.errors import DomainError

    def uncertain(*args):
        raise DomainError("upstream_timeout","fake provider disconnected")
    monkeypatch.setattr(REGISTRY, "_upstream", uncertain)
    code = """export default async ({tools}) => {
  try {await tools.call('iwencai::query_market_data', {symbol:'B'}, 'uncertain.1')} catch {}
  return {summary:'不能公布此结果'};
}"""
    _, [item] = prepare(factory, planned, code, tools=[quote[0]])
    branch_runtime.dispatch(item)
    assert output(factory, item) == ("WAITING","unknown_call",None)
    with factory() as s:
        call = s.scalar(select(ToolInvocation).where(ToolInvocation.task_run_id == item["run_id"]))
        assert call.status == "unknown" and not call.provenance_ids
        assert branch_runtime.claim(s, planned, capacity=1) == []


def test_capacity_queue_does_not_acquire_task_run_and_can_be_cancelled(factory, planned, monkeypatch):
    from finance_multiagent.infrastructure.persistence.models.models import Task
    from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import root_state as root_execution
    from finance_multiagent.application.research import planning as dynamic_plan

    services()
    monkeypatch.setenv("FMA_S4_GLOBAL_SLOTS", "1")
    with factory() as s:
        p = root_execution.locked(s, planned)
        p.execution_mode = "hybrid"
        from finance_multiagent.application.compat.profiles import from_legacy
        p.root_spec = {**p.root_spec, "harness_profile": from_legacy("hybrid").to_dict()}
        root = root_execution.claim(s, planned)
        dynamic_plan.write_todos(s, root, {"request_id":"queue","base_version":1,"reason":"占用一个槽位",
            "add":[{"key":key,"kind":"ptc","objective":key,
                    "program":{"code":"export default async () => ({summary:'计算完成'})"}}
                   for key in ("a1","b2")]})
        accepted, = branch_runtime.claim(s, planned, capacity=2)
        row = dynamic_plan.rows(s, p)["b2"]
        assert row.status == "WAITING" and row.waiting_reason == "sandbox_queued" and row.current_task_run_id is None
        queued = s.scalar(select(SandboxExecution).where(SandboxExecution.task_id == row.id))
        assert queued.status == "queued" and queued.task_run_id is None
        dynamic_plan.cancel_branch(s, planned, row.id, reason="取消排队")
        cancelled_id = row.id
        s.commit()
    branch_runtime.dispatch(accepted)
    assert output(factory, accepted)[0] == "SUCCEEDED"
    with factory() as s:
        assert s.get(Task, cancelled_id).status == "CANCELLED"
        assert s.scalar(select(SandboxExecution).where(SandboxExecution.task_id == cancelled_id)).status == "cancelled"


def test_runner_only_sees_isolated_files_and_no_network(factory, planned):
    from finance_multiagent.application.research import branches as branch_runtime

    code = r"""import fs from 'node:fs/promises';
import os from 'node:os';
export default async () => {
  if (process.getuid() === 0 || Object.keys(os.networkInterfaces()).some(n => n !== 'lo')) throw Error('isolation');
  const memory = await fs.readFile('/sys/fs/cgroup/memory.max','utf8')
    .catch(() => fs.readFile('/sys/fs/cgroup/memory/memory.limit_in_bytes','utf8'));
  if (Number(memory) !== 536870912) throw Error('memory quota');
  const status = await fs.readFile('/proc/self/status','utf8');
  if (!/NoNewPrivs:\s+1/.test(status) || !/CapEff:\s+0+\b/.test(status)) throw Error('process restrictions');
  if (process.env.MODEL_KEY || process.env.MINIO_ROOT_PASSWORD || process.env.POSTGRES_PASSWORD) throw Error('env');
  for (const forbidden of ['/var/run/docker.sock', '/workspaces', '/staging']) {
    if (await fs.stat(forbidden).catch(() => null)) throw Error('unexpected mount');
  }
  let wrote = false;
  try { await fs.writeFile('/input/probe', 'value'); wrote = true; } catch {}
  if (wrote) throw Error('input is writable');
  return {summary:'隔离限制生效'};
}"""
    _, [item] = prepare(factory, planned, code)
    branch_runtime.dispatch(item)
    assert output(factory, item)[2]["summary"] == "隔离限制生效"


def test_missing_required_file_leaves_result_pending_and_preserves_capture(factory, planned):
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.runtime import sandbox as sandbox_client

    _, [item] = prepare(factory, planned, "export default async () => ({summary:'部分完成'})", files=["required.csv"])
    try:
        branch_runtime.dispatch(item)
        assert output(factory, item) == ("WAITING","sandbox_output_missing",None)
        snapshot = sandbox_client().inspect(item["sandbox_id"])
        assert snapshot["result"]["summary"] == "部分完成" and snapshot["files"] == {}
        with factory() as s:
            assert branch_runtime.claim(s, planned, capacity=1) == []
    finally:
        sandbox_client().release(item["sandbox_id"])


def test_restart_adopts_committed_provenance_before_issuing_new_requests(factory, planned, quote, monkeypatch):
    from finance_multiagent.infrastructure.persistence.models.execution import ToolInvocation
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.infrastructure.persistence.models.models import TaskRun
    from finance_multiagent.infrastructure.persistence.models.sandbox import SandboxExecution
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.research import programs as ptc_runtime
    from finance_multiagent.shared.clock import now

    tool, seen = quote
    code = """export default async ({tools}) => {
  const q = await tools.call('iwencai::query_market_data', {symbol:'A'}, 'quote.first');
  return {summary:'价格 '+q.data.price};
}"""
    _, [initial] = prepare(factory, planned, code, tools=[tool])

    class InjectedCrash(BaseException):
        pass

    original = ptc_runtime.settle_call
    def interrupt(s, call, status, **kwargs):
        if call.tool == tool and status == "succeeded":
            raise InjectedCrash()
        return original(s, call, status, **kwargs)

    monkeypatch.setattr(ptc_runtime, "settle_call", interrupt)
    with pytest.raises(InjectedCrash):
        branch_runtime.dispatch(initial)
    monkeypatch.setattr(ptc_runtime, "settle_call", original)
    with factory() as s:
        call = s.scalar(select(ToolInvocation).where(ToolInvocation.task_run_id == initial["run_id"]))
        assert call.status == "running"
        s.get(TaskRun, initial["run_id"]).lease_expires_at = now()-timedelta(seconds=1)
        s.commit()
    with factory() as s:
        branch_runtime.recover(s, s.get(Plan, planned, with_for_update=True))
        resumed, = branch_runtime.claim(s, planned, capacity=1)
        s.commit()
    assert resumed["run_id"] != initial["run_id"] and resumed["sandbox_id"] != initial["sandbox_id"]
    try:
        branch_runtime.dispatch(resumed)
        assert output(factory, resumed)[2]["summary"] == "价格 4"
        assert seen == ["A"]
        with factory() as s:
            assert s.get(SandboxExecution, initial["sandbox_id"]).status == "interrupted"
    finally:
        ptc_runtime.release(initial["sandbox_id"])


def test_program_parameters_are_executed_and_returned_by_calculation_api(factory, planned):
    from finance_multiagent.application.api.knowledge import calculation
    from finance_multiagent.infrastructure.persistence.models.models import Plan
    from finance_multiagent.application.research import branches as branch_runtime
    from finance_multiagent.application.accounts.auth import actor_id
    from uuid import UUID

    _, [owner] = prepare(factory, planned, """
import {writeFile} from 'node:fs/promises';
export default async ({input,output})=>{
  await writeFile(output+'/model.json', JSON.stringify({value:input.rate*100}));
  return {summary:'计算结果 '+(input.rate*100)};
}""",parameters={"rate":0.25},assumptions=["固定税率"],files=["model.json"])
    branch_runtime.dispatch(owner)
    state, _, result = output(factory,owner)
    assert state=="SUCCEEDED" and result["summary"]=="计算结果 25"
    with factory() as s:
        plan=s.get(Plan,planned)
        token=actor_id.set(UUID(plan.root_spec["initiator_id"]))
        try:
            from finance_multiagent.application.delivery.results import service as result_delivery
            from finance_multiagent.application.delivery.results.quality import ResultBody
            from finance_multiagent.application.delivery.results.quality import Claim
            from finance_multiagent.infrastructure.persistence.models.execution import PlanRun
            from finance_multiagent.shared.ids import encode_id
            from finance_multiagent.shared.ids import decode_id
            from finance_multiagent.infrastructure.persistence.models.models import Artifact
            from finance_multiagent.infrastructure.storage.artifact_bytes import read_artifact
            body=ResultBody(summary=result["summary"], claims=[Claim(key="tax",kind="calculation",text="税额",value="25",
                                calculation=result["execution_id"],calculation_output=result["artifact_refs"][0]["artifact_id"])])
            version,_,_=result_delivery.add_version(s,plan,s.get(PlanRun,plan.current_plan_run_id),body)
            view=calculation(result["execution_id"],encode_id("rv",version.id),s)
            file=s.get(Artifact,decode_id("art",view["output_refs"][0]["artifact_id"]))
            assert json.loads(read_artifact(file))["value"]==view["parameters"]["rate"]*100
            assert view["parameters"]=={"rate":0.25} and view["assumptions"]==["固定税率"]
            assert view["code_ref"]["content_hash"] and view["environment"] and view["output_refs"]
        finally:
            actor_id.reset(token)
