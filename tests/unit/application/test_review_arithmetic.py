import pytest

from finance_multiagent.application.delivery.results import quality as q


@pytest.mark.parametrize(("op", "values"), [
    ("divide", ["2"]), ("divide", ["1", "0"]), ("percent_change", ["0", "1"]),
    ("subtract", ["7","2","1"]), ("add", []),
])
def test_invalid_calculation_produces_an_unverifiable_finding(op, values):
    refs = [f"ev_{i}" for i in range(len(values))]
    evidence = {ref: {"locator":{"row":i}, "value":value} for i,(ref,value) in enumerate(zip(refs,values))}
    claim = q.Claim(key="x", kind="calculation", text="结果", value="5", evidence=refs, calculation="calc")
    record = {"rule":f"decimal-{op}.v1", "inputs":values,"input_refs":refs, "output":"5",
              "parameters":{}, "environment":"test", "code_sha256":"fixed", "output_locator":{"field":"n"}}
    assert q.check_claim(claim, evidence, {"calc":record})["outcome"] == "unverifiable"


def test_malformed_persisted_rule_is_unverifiable():
    ref = "ev_1"
    claim = q.Claim(key="x", kind="calculation", text="合计", evidence=[ref],calculation="c")
    record = dict(rule=[], input_refs=[ref], code_sha256="test",environment="test",output="1",parameters={},output_locator="v")
    assert q.check_claim(claim,{ref:{"locator":"p1","value":"1"}},{"c":record})["outcome"] == "unverifiable"
