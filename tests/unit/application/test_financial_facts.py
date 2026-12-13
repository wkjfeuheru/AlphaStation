from finance_multiagent.application.sources.iwencai import normalize_result
from finance_multiagent.application.sources.financial_facts import preview


def sample():
    return {"datas":[{"股票代码":"600519.SH", "收盘价[20251231]":10.52, "最新价":"13.4",
                      "归母净利润[20251231]":"1.2","归母净利润[20241231]":"1"}],
            "columns":[{"index_name":"收盘价:前复权","key":"收盘价[20251231]","timestamp":"20251231","unit":"元"},
                       *[{"index_name":"归属于母公司所有者的净利润","key":"归母净利润["+year+"1231]",
                          "unit":"万元","currency":"CNY","consolidation":"consolidated","accounting_basis":"CAS",
                          "window":"annual"} for year in ("2025","2024")]]}


def normalize(raw):
    return normalize_result("iwencai","query_finance_data", raw).items[0]


def test_dynamic_columns_are_not_interchangeable():
    for nested in [False,True]:
        raw = sample()
        item = normalize({"data":raw} if nested else raw)
        facts = item["financial_facts"]
        price = facts["close_qfq_20251231"]
        assert price["value"]=="10.52" and price["adjustment"]=="qfq"
        assert price["json_pointer"] == ("/data" if nested else "") + "/datas/0/收盘价[20251231]"
        assert facts["parent_net_profit_20251231"]["value"]=="12000.0"
        assert facts["parent_net_profit_20241231"]["unit"]=="元"
        assert "period" in facts["price"]["missing"]
        assert len(preview([item],["ev_row"]))==3


def test_conflicts_and_missing_values_are_not_promoted():
    raw = sample()
    raw["columns"][0]["timestamp"]="20251230"
    raw["datas"][0]["归母净利润[20241231]"]="--"
    raw["columns"][1]["currency"]="USD"
    item = normalize(raw)
    assert not preview([item],["ev_row"])


def test_claim_binds_the_exact_period_metric_and_adjustment():
    from finance_multiagent.application.delivery.results.quality import Claim, ResultBody, checks
    ref = "ev_"+"1"*32
    row = normalize(sample())
    evidence = {ref:{**row,"value":sample()["datas"][0]}}
    claim = Claim(kind="fact",key="p",subject="600519.SH", value="10.52", period="2025-12-31",
                  unit="元", currency="CNY", value_field="close_qfq_20251231",
                  text="600519.SH 2025-12-31 前复权收盘价为10.52元",evidence=[ref])
    def audit(c):
        return checks(ResultBody(summary=c.text, claims=[c]), evidence, {}, require_fact=True)
    assert all(i["outcome"]=="passed" for i in audit(claim))
    for cutoff, valid in [("2025-12-31", True), ("2024-12-31", False)]:
        body = ResultBody(summary=claim.text, claims=[claim], disclosures={"data_cutoff":cutoff})
        assert all(i["outcome"]=="passed" for i in checks(body,evidence,{})) == valid
    for change in [{"unit":"万元"}, {"period":"2025-12-30"}, {"value":"10.51"}, {"subject":"000858.SZ"},
                   {"text":claim.text.replace("前复权","不复权")}, {"text":claim.text.replace("收盘","开盘")},
                   {"value_field":"close_raw_20251231"}]:
        assert audit(claim.model_copy(update=change))[0]["outcome"] != "passed"


def test_growth_inputs_can_bind_two_columns_in_one_row():
    from finance_multiagent.application.delivery.results.quality import Claim, check_claim
    ref = "ev_"+"2"*32
    evidence = {ref:{**normalize(sample()),"value":sample()["datas"][0]}}
    claim = Claim(kind="calculation",key="g",subject="600519.SH",period="2025-12-31",value="20",
        unit="%",text="600519.SH 2025-12-31 归母净利润增长率为20%", calculation="calc_id", evidence=[ref],
        calculation_rule="decimal-percent_change.v1",calculation_input_bindings=[
            {"evidence_ref":ref,"field_id":f"parent_net_profit_{year}1231"} for year in (2024,2025)])
    record = dict(input_refs=[ref,ref],inputs=["10000","12000"],code_sha256="source",environment="image",
                  output="20",output_locator={"field":"value"},parameters={},rule=claim.calculation_rule)
    assert check_claim(claim,evidence,{"calc_id":record})["outcome"]=="passed"
    claim.calculation_input_bindings.reverse()
    assert check_claim(claim,evidence,{"calc_id":record})["outcome"]=="unverifiable"
    claim.calculation_input_bindings.reverse()
    evidence[ref]["financial_facts"]["parent_net_profit_20241231"]["window"]="single_quarter"
    assert check_claim(claim,evidence,{"calc_id":record})["outcome"]=="unverifiable"


def test_scheduled_adjustment_must_match_actual_column_metadata():
    from types import SimpleNamespace
    from uuid import uuid4
    from finance_multiagent.application.automations.objectives import objectives
    from finance_multiagent.application.automations.verification import data_refs
    row = SimpleNamespace(id=uuid4(), source="iwencai",tool="iwencai::query_market_data",
                          cache_hit=False,result_artifact_ref=None,raw_result=sample())
    session = SimpleNamespace(scalars=lambda stmt:[row],get=lambda *a,**kw:None)
    turn = SimpleNamespace(id=uuid4(),workspace_id=uuid4())
    def matches(goal):
        return bool(data_refs(session, turn, [], objectives("查询600519.SH 2025-12-31 "+goal),"")[0])
    assert matches("前复权收盘价")
    assert not matches("不复权收盘价")
    assert not matches("后复权收盘价")
    assert not matches("前复权K线")
    assert matches("归母净利润")
    assert not matches("净利润")
