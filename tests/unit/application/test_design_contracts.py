import pytest


@pytest.mark.parametrize(("request_text", "formats"), [
    ("只在网页展示，不要生成 PDF", []), ("请把结果保存成 Excel", ["xlsx"]),
    ("生成 PDF 和 Word，不要导出 CSV", ["docx", "pdf"]), ("读取 PDF 附件并导出 Excel", ["xlsx"]),
])
def test_requested_formats(request_text, formats):
    from finance_multiagent.application.delivery.results.service import delivery_requirements
    assert delivery_requirements(request_text, {})["formats"] == formats


@pytest.mark.parametrize(("objective", "expected"), [
    ("按最新披露的数据对比五家公司", True), ("只需要截至2023年的历史数据", False),
    ("允许使用缓存", False), ("不需要最新行情", False)])
def test_freshness_for_batch_research(objective, expected):
    from finance_multiagent.application.research.routing import route
    decision = route(objective, capabilities={"ptc"}, classify=lambda _: {
        "intent":"compare","scope":{},"completion":"对比","dynamic":False,"programmatic":True,"missing":[],"reason":"批量"})
    assert decision.features.get("fresh") is expected


def test_source_adapter_preserves_original_and_normalizes_known_scales():
    from finance_multiagent.application.sources.observations import normalize_result
    raw = {"subject":"公司A","metric":"营业收入","value":"2.50","unit":"万元","currency":"CNY",
           "period":"2025/12/31","consolidation":"合并","source_version":"1"}
    row, = normalize_result("financekb-fundamentals","get_financial_statements", {"items":[raw]}).items
    assert row["period"] == "2025-12-31"
    assert row["normalized_fact"]["value"] == "25000.00"
    assert row["normalized_fact"]["unit"] == "元"
    assert row["conversions"]["period"]["original"] == raw["period"]
    assert raw["value"] == "2.50"


def test_resources_and_pending_action_filters():
    from finance_multiagent.composition.web import app
    paths = app.openapi()["paths"]
    assert "get" in paths["/api/v1/settings/resources"]
    assert {"kind","workspace_id"} <= {p["name"] for p in paths["/api/v1/pending-actions"]["get"]["parameters"]}


def test_quote_uses_direct_mode_and_required_code_waits_for_sandbox():
    from finance_multiagent.application.research import routing as r
    source = dict(intent="quote",scope={"ticker":"600519.SH"},completion="最新股价",dynamic=False,
                  programmatic=True,requirements=["data.market"],reason="仅为便捷取数",missing=[])
    def run(intent):
        return r.route("研究",classify=lambda _:intent,capabilities={"direct","planning"},
                       available_requirements=["data.market"])
    assert run(source).selected_mode == "direct"
    assert run({**source,"intent":"comparison","code_essential":False}).status == "selected"
    assert run({**source,"code_essential":True}).status == "waiting"


def test_natural_long_term_preference_excludes_single_turn():
    from finance_multiagent.harness.capabilities.memory.intent import disposition, PROMPT
    assert "仅本次" in PROMPT or "只适用于本次" in PROMPT
    args = dict(confidence=.95,explicit=True,ambiguous=False,threshold=.9)
    assert disposition(**args,detected=True,denied=False)=="accepted"
    assert disposition(**args,detected=False,denied=True)=="rejected"


def test_comparable_facts_keep_both_sources_and_require_unambiguous_authority():
    from finance_multiagent.application.provenance.source_conflicts import compare
    fact = dict(subject="A",metric="营业收入",period="2025",unit="元",currency="CNY",
                consolidation="合并",revision="first",value="12")
    rows = [("ev_a","issuer",fact), ("ev_b","vendor",{**fact,"value":"13"})]
    assert compare(rows, [])[0]["selected"] is None
    assert compare(rows, ["issuer"])[0]["selected"] == "ev_a"
    assert compare(rows, ["issuer"])[0]["evidence"] == ["ev_a","ev_b"]
    assert not compare([rows[0], ("ev_b","vendor",{**fact,"value":"12.00"})], [])
    assert not compare([rows[0], ("ev_b","vendor",{**fact,"period":"2024","value":"14"})], [])


def test_program_keeps_declared_assumptions_and_model_parameters():
    from finance_multiagent.harness.ports.sandbox import PythonProgram
    p = PythonProgram(code="pass",parameters={"rate":"0.07"},assumptions=["固定折现率"])
    assert p.parameters == {"rate":"0.07"} and p.assumptions == ["固定折现率"]


def test_connector_handshake_reports_data_coverage_separately():
    from types import SimpleNamespace
    from finance_multiagent.application.sources.service import SourceService
    c=SimpleNamespace(transport="internal",name="workspace-files",discovered_tools=[])
    response=SourceService().handshake(None,c,commit=False)
    assert response["data_coverage"]=="unverified" and response["reachable"]


def test_scanned_page_remains_located_and_reviewable(monkeypatch):
    from io import BytesIO
    from pypdf import PdfWriter
    from finance_multiagent.infrastructure.documents import ocr as page_ocr
    from finance_multiagent.application.workspaces import knowledge as research_files
    writer = PdfWriter()
    writer.add_blank_page(width=80, height=80)
    stream = BytesIO()
    writer.write(stream)
    monkeypatch.setattr(page_ocr,"extract",lambda raw,page,deadline:"现金流 320")
    entry, = research_files._entries_pdf(stream.getvalue())
    assert entry["locator"]["page"] == 1 and entry["excerpt"] == "现金流 320"
    assert "requires_ocr_review" in entry["missing"]
    monkeypatch.setattr(page_ocr,"extract",lambda *args:None)
    assert next(research_files._entries_pdf(stream.getvalue()))["missing"] == ["needs_ocr"]


def test_daily_logs_expire_only_managed_closed_days(tmp_path):
    from datetime import date
    from finance_multiagent.infrastructure.events.logging import expire
    for name in ["worker-2025-01-01.log","worker-2025-01-02.log","manual.log"]:
        (tmp_path/name).write_text("example")
    expire(tmp_path, date(2025,2,1), 30)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["manual.log","worker-2025-01-02.log"]


def test_population_deviation_rule_is_limited_to_calibrated_units_and_range():
    from finance_multiagent.application.delivery.results import quality as q
    refs=["ev_a","ev_b","ev_c"]
    evidence={ref:{"value":value,"unit":"元","locator":{"row":n}} for n,(ref,value) in enumerate(zip(refs,[1,2,3]))}
    claim=q.Claim(key="stat",kind="calculation",text="总体标准差",value="0.82",precision=2,
                  unit="元",evidence=refs,calculation="calc_x")
    record={"input_refs":refs,"inputs":[1,2,3],"output":0.816496580927726,"code_sha256":"code",
            "environment":"py","parameters":{},"output_locator":{"field":"value"},"rule":"pstdev-binary64.v1"}
    def outcome():
        return q.check_claim(claim,evidence,{"calc_x":record})["outcome"]
    assert outcome()=="passed"
    record["output"]=0.817
    assert outcome()=="failed"
    evidence["ev_c"]["unit"]="万元"
    assert outcome()=="unverifiable"


def test_statistical_rule_matches_reference_and_rejects_uncalibrated_inputs():
    from statistics import pstdev
    from random import Random
    from finance_multiagent.application.delivery.results import quality as q
    rng=Random(4112)
    samples=[[0,0],[-1000000,1000000],[999999,1000000]]+[
        [rng.randint(-1000000,1000000) for _ in range(n)] for n in (2,3,8,16,30)]
    for values in samples:
        refs=[f"ev_{i}" for i in range(len(values))]
        result=str(pstdev(values))
        claim=q.Claim(key="stat",kind="calculation",text="总体标准差",value=result,unit="元",
                      evidence=refs,calculation="calc_x")
        evidence={r:{"value":v,"locator":{"row":i},"unit":"元"} for i,(r,v) in enumerate(zip(refs,values))}
        record={"input_refs":refs,"inputs":values,"output":result,"output_locator":{"field":"value"},
                "code_sha256":"code","environment":"python","parameters":{},"rule":"pstdev-binary64.v1"}
        assert q.check_claim(claim,evidence,{"calc_x":record})["outcome"]=="passed"
