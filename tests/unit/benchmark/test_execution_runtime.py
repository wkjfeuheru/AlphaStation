from types import SimpleNamespace

import pytest


def test_adaptor_visibility_and_scope():
    from benchmarks.execution.runner import Tools
    from finance_multiagent.harness.tools.catalog import ToolCatalog

    tools = Tools(10)
    registry = ToolCatalog(tools.adapters)
    assert len(registry.entries()) == 25
    assert not registry.visible({})
    name = "query_finance_data"
    contract = registry.load(name)
    assert [
        t.name
        for t in registry.visible({"loaded_tools": {name: contract["fingerprint"]}})
    ] == [name]
    query = {"query": "贵州茅台2025年营业收入"}
    assert tools.invoke(name, query)["datas"][0]["revenue"] == 1180
    assert not tools.business[-1]["reused"]
    tools.invoke(name, query)
    assert not tools.business[-1]["reused"]


def test_does_not_run_outside_isolation():
    from benchmarks.execution.runner import run_isolated

    with pytest.raises(ValueError):
        run_isolated(SimpleNamespace(), {}, None)


def test_replay_deduplicates_and_does_not_guess_missing_calls(tmp_path):
    import json

    from benchmarks.execution.history import replay

    assert replay(tmp_path)["status"] == "missing"
    run = dict(
        run_id="a",
        mode="ptc",
        tokens=123,
        model_calls=2,
        success=True,
        business_calls=1,
        receipt_hits=0,
    )
    (tmp_path / "runs.jsonl").write_text(json.dumps(run))
    event = json.dumps(dict(seq=1, run_id="a", type="business.result"))
    (tmp_path / "events.jsonl").write_text(event + "\n" + event)
    report = replay(tmp_path)
    assert report["observed"]["business.result"] == 1
    assert report["status"] == "incomplete"
    assert report["TSA"] is None
