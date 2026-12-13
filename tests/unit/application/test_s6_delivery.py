import json
from io import BytesIO
from zipfile import ZipFile


def test_numeric_checks_preserve_source_scope_and_half_up():
    from finance_multiagent.application.delivery.results import quality as q

    fact = q.Claim(key="roe", kind="fact", text="ROE", evidence=["ev_1"],
                   value="-12.35", unit="%", subject="A", period="2025", precision=2)
    source = {"value": "-12.345", "unit": "%", "subject": "A", "period": "2025", "locator": {"row": 1}}
    result = q.check_claim(fact, {"ev_1": source}, {})
    assert result["outcome"] == "passed"
    assert result["rule"] == "display-half-up.v1"
    assert q.check_claim(fact, {"ev_1": {**source, "period": "2024"}}, {})["outcome"] == "failed"
    assert q.check_claim(fact, {}, {})["outcome"] == "unverifiable"
    assert q.check_claim(fact.model_copy(update={"evidence": []}), {}, {})["outcome"] == "unverifiable"


def test_calculation_without_versioned_rule_is_unverifiable():
    from finance_multiagent.application.delivery.results import quality as q

    claim = q.Claim(key="calc", kind="calculation", text="合计", value="1.01",
                    evidence=["ev_1", "ev_2"], calculation="calc_1")
    evidence = {"ev_1": {"value": "1", "locator": {"row": 1}},
                "ev_2": {"value": "0.01", "locator": {"row": 2}}}
    calculation = {"input_refs": ["ev_1", "ev_2"], "code_sha256": "fixed", "environment": "runtime",
                   "output": "1.01", "parameters": {}, "output_locator": {"field": "total"}}
    assert q.check_claim(claim, evidence, {"calc_1": calculation})["outcome"] == "unverifiable"
    approved = {**calculation, "rule": "decimal-sum.v1", "inputs": ["1", "0.01"]}
    assert q.check_claim(claim, evidence, {"calc_1": approved})["outcome"] == "passed"
    assert q.check_claim(claim.model_copy(update={"value": "1.02"}), evidence,
                         {"calc_1": approved})["outcome"] == "failed"


def test_delivery_state_requires_exact_purpose_and_required_files():
    from finance_multiagent.application.delivery.results import quality as q

    assert q.delivery_state(ready=True, review="passed", confirmation=True,
                           required={"pdf"}, formats={"docx": "succeeded", "pdf": "failed"}) == "incomplete"
    assert q.delivery_state(ready=True, review="blocked", confirmation=True,
                           required=set(), formats={}) == "incomplete"
    assert q.delivery_state(ready=True, review="passed", confirmation=False,
                           required=set(), formats={}) == "incomplete"
    assert q.delivery_state(ready=True, review="passed", confirmation=True,
                           required={"docx"}, formats={"docx": "succeeded", "pdf": "failed"}) == "complete"


def test_csv_has_consistent_sources_and_escapes_formulas():
    from finance_multiagent.application.delivery.results.quality import ResultBody
    from finance_multiagent.application.delivery.results.quality import DataTable
    from finance_multiagent.application.delivery.results.quality import TableRow
    from finance_multiagent.application.delivery.results.render import render

    body = ResultBody(summary="表格", tables=[DataTable(key="sample", columns=["name", "rate"],
        rows=[TableRow(values=["=1+1", "-1.0"], evidence=["ev_1"])])])
    mime, name, content = render("csv", body, {"ev_1": {"locator": {"row": 1}}},
                                 version="rv_1", content_hash="test", purpose="internal_research")
    assert mime == "application/zip" and name.endswith(".zip")
    with ZipFile(BytesIO(content)) as bundle:
        assert set(bundle.namelist()) == {"data/sample.csv", "sources.json", "README.md"}
        parsed = json.loads(bundle.read("sources.json"))
        assert parsed["result_version_id"] == "rv_1"
        assert parsed["data_files"][0]["rows"][0]["evidence"] == ["ev_1"]
        assert "'=1+1,-1.0" in bundle.read("data/sample.csv").decode("utf-8-sig")


def test_delivery_api_contract_registered():
    from finance_multiagent.composition.web import app

    routes = app.openapi()["paths"]
    assert "post" in routes["/api/v1/result-versions/{id}/revisions"]
    assert "post" in routes["/api/v1/exports/{id}/retry"]
    assert "post" in routes["/api/v1/pending-actions/{id}/responses"]


def test_delivery_requirements_recognize_chinese_text_adjacent_to_format():
    from finance_multiagent.application.delivery.results.service import delivery_requirements

    direct = delivery_requirements("生成正式研报并导出PDF和Word，明确用于投决", {})
    assert direct["formats"] == ["docx", "pdf"] and direct["required_kind"] == "report"
    assert direct["purpose"] == "investment_decision"
    assert delivery_requirements("可能对外发布，生成PDF", {})["ambiguous"]


def test_stable_review_impact_covers_dependencies_and_core_change():
    from finance_multiagent.application.delivery.results.quality import Claim
    from finance_multiagent.application.delivery.results.quality import ResultBody
    from finance_multiagent.application.delivery.results.quality import review_impact

    fact = Claim(key="source", kind="fact", text="样本", value="42")
    derivative = Claim(key="derived", kind="calculation", text="计算", dependencies=["source"])
    base = ResultBody(summary="样本   数据", kind="report", claims=[fact, derivative])
    presentation = base.model_copy(update={"summary":"样本 数据"})
    assert review_impact(base, presentation)["scope"] == "presentation"
    revised = base.model_copy(update={"claims":[fact.model_copy(update={"value":"49"}), derivative]})
    assert review_impact(base,revised) == {"scope":"targeted","claim_keys":["derived","source"],"sections":[]}
    core = revised.model_copy(update={"assumptions":["改变关键假设"]})
    assert review_impact(base,core)["scope"] == "full"


def test_rendered_numbers_remain_bound_to_their_facts():
    from finance_multiagent.application.delivery.results import quality as q

    a = q.Claim(key="a", kind="fact", subject="甲公司", value="12", unit="亿元",
                text="甲公司收入12亿元", evidence=["ev_a"])
    b = q.Claim(key="b", kind="fact", subject="乙公司", value="98", unit="亿元",
                text="乙公司收入98亿元", evidence=["ev_b"])
    evidence = {c.evidence[0]: {"value": c.value, "subject": c.subject, "unit": c.unit,
                                "locator": {"row": i}} for i, c in enumerate((a, b), 1)}
    def accepted(**kwargs):
        data = {"summary": "甲公司收入12亿元，乙公司收入98亿元", "claims": [a, b], **kwargs}
        return all(row["outcome"] == "passed" for row in q.checks(q.ResultBody(**data), evidence, {}))

    assert accepted()
    wrong_claim = a.model_copy(update={"text": "甲公司收入98亿元"})
    assert q.check_claim(wrong_claim, evidence, {})["outcome"] != "passed"
    assert not accepted(claims=[wrong_claim, b])
    assert not accepted(summary="甲公司收入98亿元，乙公司收入12亿元")
    assert not accepted(sections=[q.Section(title="比较", text="乙公司收入12亿元", claim_keys=["a","b"])])
    def table(value):
        row = q.TableRow(values=[value], evidence=["ev_a", "ev_b"], column_claims={"金额": "a"})
        return [q.DataTable(key="values", columns=["金额"], units={"金额":"亿元"}, rows=[row])]
    assert accepted(tables=table("12亿元"))
    assert not accepted(tables=table("金额98亿元"))
    assert not accepted(assumptions=["甲公司现有收入98亿元"])
    assert not accepted(summary="甲公司收入12万元")
    assert not accepted(summary="甲公司收入９８亿元")
    assert not accepted(summary="甲公司收入.12亿元")
    assert accepted(summary="甲公司收入１２亿元")
    swapped_row = q.TableRow(values=["甲公司", "98亿元"], evidence=["ev_b"], column_claims={"金额": "b"})
    assert not accepted(tables=[q.DataTable(key="sample", columns=["标的", "金额"], rows=[swapped_row])])

    for fact, year in [(a, "2024"), (b, "2025")]:
        evidence[fact.evidence[0]].update(subject="甲公司", period=year)
    a = a.model_copy(update={"period": "2024"})
    b = b.model_copy(update={"text": "甲公司收入98亿元", "subject": "甲公司", "period": "2025"})
    assert accepted(summary="甲公司2024年收入12亿元，2025年收入98亿元")
    assert not accepted(tables=table("2024"))
    assert not accepted(summary="甲公司2024年收入98亿元，2025年收入12亿元")


def test_analysis_cannot_supply_its_own_fact_coverage():
    from finance_multiagent.application.delivery.results import quality as q
    analysis = q.Claim(key="judgment", kind="analysis", text="增长可持续", evidence=["ev_a"], value="98")
    evidence = {"ev_a": {"value": "12", "locator": {"row": 1}}}
    for text, required in [("增长可持续", True), ("收入98", False)]:
        checked = q.checks(q.ResultBody(summary=text, claims=[analysis]), evidence, {}, require_fact=required)
        assert any(row["outcome"] == "unverifiable" for row in checked)


def test_displayed_amount_keeps_its_subject_and_metric():
    from finance_multiagent.application.delivery.results import quality as q

    income = q.Claim(key="income", kind="fact", text="甲公司收入12亿元", subject="甲公司",
                     value="12", unit="亿元", evidence=["ev_income"])
    profit = income.model_copy(update={"key": "profit", "text": "甲公司利润3亿元",
                                       "value": "3", "evidence": ["ev_profit"]})
    evidence = {fact.evidence[0]: {"value": fact.value, "subject": fact.subject,
                                    "unit": fact.unit, "locator": {"row": i}}
                for i, fact in enumerate([income, profit])}

    def passed(summary, claims):
        rows = q.checks(q.ResultBody(summary=summary, claims=claims), evidence, {})
        return all(row["outcome"] == "passed" for row in rows)

    assert passed("甲公司收入为12亿元", [income])
    assert passed("收入12亿元", [income])
    assert passed("甲公司收入12亿元，利润3亿元", [income, profit])
    assert not passed("乙公司收入12亿元", [income])
    assert not passed("乙公司利润12亿元", [income])
    assert not passed("甲公司利润12亿元，收入3亿元", [income, profit])
    assert not passed("收入12亿元", [income.model_copy(update={"text": "乙公司收入12亿元"})])


def test_table_dimensions_constrain_the_value_even_when_unseen():
    from finance_multiagent.application.delivery.results import quality as q

    fact = q.Claim(key="income", kind="fact", subject="甲公司", period="2024", unit="元",
                   value="2025", text="甲公司收入2025元", evidence=["ev_income"])
    evidence = {"ev_income": {"subject": fact.subject, "period": fact.period,
                              "unit": fact.unit, "value": fact.value, "locator": {"row": 1}}}

    def result(column, label):
        row = q.TableRow(values=[label, "2025"], evidence=fact.evidence, column_claims={"收入": fact.key})
        table = q.DataTable(key="income", columns=[column, "收入"], units={"收入": "元"}, rows=[row])
        body = q.ResultBody(summary="收入", claims=[fact], tables=[table])
        return [item["outcome"] for item in q.checks(body, evidence, {})]

    assert result("标的", "甲公司") == ["passed"]
    assert result("期间", "2024") == ["passed"]
    assert result("分组", "基准情形") == ["passed"]
    assert "unverifiable" in result("标的", "乙公司")
    assert "unverifiable" in result("报告期", "2025")
    assert "unverifiable" in result("subject", "乙公司")


def test_claim_cannot_label_a_field_with_another_known_metric():
    from finance_multiagent.application.delivery.results import quality as q

    claim = q.Claim(key="income", kind="fact", subject="甲公司", value_field="revenue", value="12",
                    text="甲公司revenue为12亿元", unit="亿元", evidence=["ev_income"])
    evidence = {"ev_income": {"subject": claim.subject, "unit": claim.unit, "locator": {"row": 1},
                              "value": {"profit": "5", "revenue": "12", "revenue_growth": "2"}}}
    assert q.check_claim(claim, evidence, {})["outcome"] == "passed"
    for replacement in ("甲公司profit为12亿元", "甲公司revenue_growth为12亿元"):
        wrong = claim.model_copy(update={"text": replacement})
        assert q.check_claim(wrong, evidence, {})["outcome"] != "passed"


def test_delivery_purpose_respects_recipient_negation_and_uncertainty():
    from finance_multiagent.application.delivery.results.service import delivery_requirements

    cases = [
        ("将研究报告提供给外部客户作为正式投资建议", "external_publication", False),
        ("仅供内部研究，不对外发布", "internal_research", False),
        ("请勿将这份报告提供给外部客户", "internal_research", False),
        ("可能对外，用途尚未确定", None, True),
        ("仅供内部使用，同时发给外部客户", None, True),
        ("不用于投决，但要发给客户", "external_publication", False),
        ("提交投资委员会作为决策依据", "investment_decision", False),
        ("对外发布，并提交投委会", "external_publication", True),
        ("是否发给客户，等我确定", None, True),
        ("研究公司的客户结构", "internal_research", False),
    ]
    for objective, purpose, ambiguous in cases:
        result = delivery_requirements(objective, {})
        if purpose:
            assert result["purpose"] == purpose, objective
        assert result["ambiguous"] is ambiguous, objective


def test_document_and_receipt_only_positions_do_not_pass_citation_review():
    from finance_multiagent.application.delivery.results.quality import Claim
    from finance_multiagent.application.delivery.results.quality import ResultBody
    from finance_multiagent.application.delivery.results.quality import DataTable
    from finance_multiagent.application.delivery.results.quality import TableRow
    from finance_multiagent.application.delivery.results.quality import checks

    claim = Claim(key="trend", kind="analysis", text="需求回暖", evidence=["ev_material"])
    table = DataTable(key="observations", columns=["说明"], rows=[
        TableRow(values=["需求回暖"], evidence=["ev_material"])])
    for locator, valid in [
            ({"doc_id": "研报"}, False), ({"response": "prv_call"}, False),
            ({"doc_id": "研报", "start_page": 0}, False), ({"chunk_id": " "}, False),
            ({"doc_id": "研报", "start_page": 3}, True), ({"chunk_id": "p3-2"}, True),
            ({"row": 0}, True), ({"sheet": "摘要", "cell": "A1"}, True)]:
        result = checks(ResultBody(summary="研究结果", claims=[claim], tables=[table]),
                        {"ev_material": {"locator": locator}}, {})
        assert (result[0]["outcome"] == "passed") == valid, locator
        assert any(r["key"] == "observations:1" and r["outcome"] == "unverifiable" for r in result) == (not valid)


def test_conflicting_declared_internal_use_requires_clarification():
    from finance_multiagent.application.delivery.results.service import delivery_requirements

    config = delivery_requirements("请对外发布研究结论", {"delivery_purpose": "internal_research"})
    assert config["ambiguous"]
