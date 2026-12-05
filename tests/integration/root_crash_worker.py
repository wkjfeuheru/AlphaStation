"""Deterministic worker used only by the process-crash recovery integration test."""
import os
import sys
from typing import TypedDict
from uuid import UUID

from langgraph.graph import StateGraph, START, END
from finance_multiagent.agent.runtime import checkpointer
from finance_multiagent.db.session import session_factory
from finance_multiagent.runtime.roots import root_execution as root

assert os.getenv('FMA_S1_TEST') == '1' and os.environ['POSTGRES_DB'].endswith('_s1_test')
plan_id, crash = UUID(sys.argv[1]), sys.argv[2] == 'crash'
with session_factory()() as session:
    owner = root.claim(session, plan_id)
    assert owner
    session.commit()


class State(TypedDict):
    value: int


def calculate(state):
    assert crash, 'Completed step was replayed after process restart'
    with session_factory()() as session:
        call = root.begin_call(session, owner, 'fixture-calculate', 'fixture', {})
        root.complete_call(session, owner, call.id, {'return': 42}, provenance_ids=[])
        session.commit()
    return {'value': 42}


def conclude(state):
    assert state['value'] == 42
    if crash:
        os._exit(73)  # Terminate without cleanup after the previous checkpoint committed.
    return {'value': 43}


builder = StateGraph(State)
builder.add_node('calculate', calculate)
builder.add_node('conclude', conclude)
builder.add_edge(START, 'calculate')
builder.add_edge('calculate', 'conclude')
builder.add_edge('conclude', END)
graph = builder.compile(checkpointer=checkpointer())
config = {'configurable': {'thread_id': f'plan:{plan_id}:v1'}}
result = graph.invoke({'value': 0} if crash else None, config, durability='sync')
assert result['value'] == 43
checkpoint = graph.get_state(config).config['configurable']['checkpoint_id']
with session_factory()() as session:
    root.finish(session, owner, result, checkpoint=checkpoint)
    session.commit()
