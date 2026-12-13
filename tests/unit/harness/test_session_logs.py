import json
from uuid import uuid4

import pytest

from finance_multiagent.shared.errors import DomainError


def test_archive_roundtrip_is_immutable_and_detects_corruption(tmp_path):
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    store = FileSessionLogs(tmp_path)
    workspace, stream = str(uuid4()), str(uuid4())
    events = [{"event_id": str(uuid4()), "seq": 1, "type": "tool.result", "payload": {"text": "完整结果" * 2000}}]
    part = store.write(workspace, stream, events)
    assert store.read(workspace, stream, part) == events
    assert store.write(workspace, stream, events) == part
    path = tmp_path / workspace / stream / part["file"]
    path.write_text('{"broken":true}\n', encoding="utf-8")
    with pytest.raises(DomainError, match="log_corrupt"):
        store.read(workspace, stream, part)


def test_archive_rejects_path_escape_and_unordered_events(tmp_path):
    from finance_multiagent.infrastructure.filesystem.session_logs import FileSessionLogs
    store = FileSessionLogs(tmp_path)
    with pytest.raises(ValueError):
        store.write("../escape", str(uuid4()), [{"seq": 1}])
    with pytest.raises(ValueError):
        store.write(str(uuid4()), str(uuid4()), [{"seq": 2}, {"seq": 1}])


def test_scrub_preserves_financial_values_but_removes_credentials():
    from finance_multiagent.harness.runtime.session_logs import sanitize
    value = sanitize({"api_key": "abc", "data": {"net_profit": "100.00"},
                      "text": "Authorization: Bearer secret-value", "reasoning_content": "private"})
    assert value["api_key"] == "[REDACTED]"
    assert value["data"] == {"net_profit": "100.00"}
    assert "secret-value" not in value["text"]
    assert "reasoning_content" not in value


def test_long_logs_are_chunked_without_losing_events_or_splitting_json():
    from finance_multiagent.harness.runtime.session_logs import chunks
    events = [{"event_id": str(i), "seq": i, "payload": "研" * 40} for i in range(1, 11)]
    parts = list(chunks(events, 500))
    assert len(parts) > 1
    assert [e for part in parts for e in part] == events
    assert all(len(json.dumps(part, ensure_ascii=False).encode()) <= 500 for part in parts)


def test_gateway_transcript_keeps_full_result_and_refusal():
    import asyncio
    from dataclasses import replace
    from unit.harness.test_gateway import components
    from finance_multiagent.harness.core.contracts import ToolCall
    gateway, spec, context, _, _ = components(lambda args, ctx: {'text':'正文'*2000})
    events = []
    gateway.transcript = events.append
    call = ToolCall(id='c',logical_id='r:c',name='read')
    asyncio.run(gateway.invoke(spec,call,context))
    assert events[-1]['_log']['result']['content']['text'] == '正文'*2000
    asyncio.run(gateway.invoke(spec,call,context))
    assert events[-1]['_log']['reused'] is True
    context = replace(context,run=replace(context.run,denied_tools=frozenset({'read'})))
    asyncio.run(gateway.invoke(spec,call,context))
    assert events[-1]['_log']['result']['error'] == 'PERMISSION_DENIED'


@pytest.mark.parametrize('tool_name',['read','execute_code','missing'])
def test_native_loop_transcript_and_terminal_resume_keep_business_execution_once(tool_name):
    import asyncio
    from dataclasses import replace
    from unit.harness.test_gateway import components
    from unit.harness.test_engine import Model
    from support.native_fixtures import MemoryCheckpoints
    from finance_multiagent.harness.core.engine import AgentEngine
    from finance_multiagent.harness.core.contracts import ModelResponse
    from finance_multiagent.harness.tools.registry import ToolRegistry
    from finance_multiagent.harness.tools.dispatcher import ToolDispatcher
    from finance_multiagent.harness.capabilities.telemetry.transcript import TranscriptMiddleware
    executions=[]
    gateway,spec,context,_,_=components(lambda args,ctx: executions.append(tool_name) or {'value':'complete'})
    spec=replace(spec,name=tool_name,executor_kind='ptc' if tool_name=='execute_code' else 'direct')
    context=replace(context,run=replace(context.run,allowed_tools=frozenset({tool_name})))
    events=[]
    gateway.transcript=events.append
    model=Model([ModelResponse(tool_calls=[{'id':'c','name':tool_name,'arguments':{}}]),ModelResponse(content='done')])
    store=MemoryCheckpoints()
    engine=AgentEngine(model=model,dispatcher=ToolDispatcher(ToolRegistry(lambda:[] if tool_name=='missing' else [spec]),gateway),checkpoints=store,
                       middleware=[TranscriptMiddleware(events.append,run=context.run)])
    outcome=asyncio.run(engine.run(context,messages=[{'role':'user','content':'execute'}]))
    assert outcome.answer=='done'
    count=len(events)
    assert asyncio.run(engine.run(context,resume=True)).answer=='done'
    assert len(events)==count and executions==([] if tool_name=='missing' else [tool_name])
    assert events[0]['run_id']==context.run.run_id and events[0]['role']=='main'
    if tool_name=='missing':
        assert events[1]['_log']['result']['error']=='TOOL_UNAVAILABLE'
        assert [e['type'] for e in events]==['transcript.agent_result','transcript.tool_message','transcript.agent_result']
    else:
        assert [e['type'] for e in events]==['transcript.agent_result','transcript.tool_call','transcript.tool_result','transcript.tool_message','transcript.agent_result']
