from types import SimpleNamespace
from uuid import uuid4

import pytest

from finance_multiagent.application.automations.objectives import objectives
from finance_multiagent.application.automations.verification import calculation, data_refs
from finance_multiagent.application.sources.measurements import latest_close_dates


@pytest.mark.parametrize("query,needs", [
    ("什么是净利润增长率，如何计算", set()),
    ("请用一句话介绍自己", set()),
    ("查询600519.SH最新股价", {"data"}),
    ("用PTC并行查询净利润计算差值并导出Excel", {"ptc", "data", "calculation", "file"}),
    ("请生成文件 missing.txt", {"file"}),
    ("使用execute_code计算2加3", {"ptc", "calculation"}),
])
def test_objectives(query, needs):
    assert set(objectives(query)["required"]) == needs


@pytest.mark.parametrize("raw,valid", [
    ("0", True), ("DONE", False), ("{}", False), ("NaN", False),
    ('{"status":"ok","result":0}', True),
    ('{"status":"unavailable","result":101}', False),
    ('{"status":"ok","missing":["period"],"value":1}', False),
    ('{"status":"partial","excluded":["missing_context"]}', False),
    ('{"comparisons":[{"growth_rate":"0.32"}]}', True),
])
def test_computation_must_have_finite_result(raw, valid):
    assert calculation(raw) is valid


def test_receipt_requires_same_subject_metric_and_period():
    row = {"股票代码":"600519.SH", "最新价":"10", "收盘价[20251231]":8}
    record = SimpleNamespace(id=uuid4(), source="iwencai", tool="iwencai::query_market_data",
                             cache_hit=False, result_artifact_ref=None, raw_result={"datas":[row]},
                             params_redacted={"query":"最新股价"})
    session = SimpleNamespace(scalars=lambda stmt: [record], get=lambda *a, **kw: None)
    turn = SimpleNamespace(id=uuid4(), workspace_id=uuid4())

    def verified(text, answer=""):
        return bool(data_refs(session, turn, [], objectives(text), answer)[0])

    assert verified("查询600519.SH在2025年12月31日收盘价")
    assert not verified("查询600519.SH在2025年12月30日收盘价")
    assert not verified("查询600519.SH和000858.SZ在2025年12月31日收盘价")
    assert not verified("查询600519.SH在2025年12月31日净利润")
    assert not verified("查询600519.SH最新股价")
    assert verified("查询600519.SH最新股价", "2025-12-31 收盘价8元")
    assert latest_close_dates(session, turn) == {"600519.SH":"2025-12-31"}
    row.pop("收盘价[20251231]")
    assert not verified("查询600519.SH最新股价", "2025-12-31")
    assert latest_close_dates(session, turn) == {}
