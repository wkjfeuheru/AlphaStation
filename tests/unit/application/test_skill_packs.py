from pathlib import Path

import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.delivery import contracts
from finance_multiagent.application.delivery import memo
from finance_multiagent.application.research import skill_bundles as skills

PACK_ROOT = Path(skills.PACK_ROOT)
RESEARCH_PACKS = [
    "evidence_research",
    "financial_analysis",
    "macro_research",
    "industry_research",
    "company_research",
]
ALL_PACKS = [*RESEARCH_PACKS, "research_review", "financial_modeling", "report_comment"]
EXPECTED_VERSION = {"financial_analysis": "1.1.1", "financial_modeling": "1.3.2", "report_comment": "0.4.0",
                    "evidence_research": "1.0.3", "industry_research": "1.1.0", "research_review": "1.0.3",
                    "macro_research": "1.1.0", "company_research": "1.1.0"}
FRONTMATTER_KEYS = {"name", "description", "version", "allowed-tools"}


def test_shipped_skills_are_the_shared_method_and_sop_packs():
    from finance_multiagent.application.research.roles import catalog

    directories = {path.name for path in PACK_ROOT.iterdir() if path.is_dir() and path.name != "__pycache__"}
    assert directories == set(ALL_PACKS) == set(skills.CATALOG)
    roles = catalog()
    assert roles["risk"].skills == roles["reviewer"].skills == ("research_review",)
    assert "financial_modeling" in roles["valuation_analyst"].skills
    assert "python.execute" not in roles["valuation_analyst"].tools


def read_pack(name):
    directory = PACK_ROOT / name
    return {
        p.relative_to(directory).as_posix(): p.read_text(encoding="utf-8")
        for p in directory.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and p.suffix in {".md", ".yaml"}
    }


def frontmatter(text):
    assert text.startswith("---"), "SKILL.md 必须以 frontmatter 开始"
    parsed = {}
    for line in text.split("---", 2)[1].splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            parsed[key.strip()] = value.strip()
    return parsed


@pytest.mark.parametrize("name", ALL_PACKS)
def test_pack_has_skill_and_references(name):
    files = read_pack(name)
    assert "SKILL.md" in files
    header = frontmatter(files["SKILL.md"])
    assert header["name"] == name
    assert header["version"] == EXPECTED_VERSION.get(name, "1.0.1")
    assert set(header) <= FRONTMATTER_KEYS, "frontmatter 只允许 name/description/version/allowed-tools"
    refs = [p for p in files if p.startswith("references/") and p.endswith(".md")]
    assert len(refs) >= 2, f"{name} 至少需要两个参考文件"
    for path in refs:
        assert files[path].startswith("# "), f"{path} 需以一级标题开始"
        assert len(files[path]) > 200, f"{path} 内容过短"


@pytest.mark.parametrize("name", [*RESEARCH_PACKS, "research_review"])
def test_pack_does_not_load_other_bundles(name):
    for path, text in read_pack(name).items():
        for other in [*RESEARCH_PACKS, "research_review"]:
            if other != name:
                assert f'"{other}"' not in text, f"{path} 出现跨包引用 {other}"


def test_skill_md_no_longer_declares_output_contract():
    for name in [*RESEARCH_PACKS, "research_review"]:
        text = read_pack(name)["SKILL.md"]
        assert "```json" not in text, f"{name} 不应再内嵌交付契约示例"
        assert "## 交付结构" in text, f"{name} 需保留对系统契约的指引"


def test_pack_files_exposes_version_and_scripts():
    files, version, header = skills.pack_files("financial_analysis")
    assert version == header["version"] == EXPECTED_VERSION["financial_analysis"]
    assert "scripts/growth.py" in files
    assert "scripts/ratios.py" in files
    assert "scripts/io_contract.py" in files
    _, evidence_version, _ = skills.pack_files("evidence_research")
    assert evidence_version == EXPECTED_VERSION["evidence_research"]
    _, report_version, _ = skills.pack_files("report_comment")
    assert report_version == EXPECTED_VERSION["report_comment"]


def test_shared_scripts_stay_identical():
    analysis = skills.pack_files("financial_analysis")[0]
    modeling = skills.pack_files("financial_modeling")[0]
    for path in ("scripts/growth.py", "scripts/ratios.py", "scripts/io_contract.py"):
        assert analysis[path] == modeling[path]
        assert not (PACK_ROOT / "financial_analysis" / path).exists()


def test_memo_schema_and_validation_are_wired():
    assert contracts.MEMO_SCHEMA["required"] == ["memo_type", "subject", "claims", "gaps", "posture"]
    props = contracts.port_properties("composite", ["memo"])
    assert props["memo"] is contracts.MEMO_SCHEMA
    props = contracts.port_properties("review", ["verdict"], include_verdict=True)
    assert props["verdict"] is contracts.VERDICT_SCHEMA
    assert contracts.port_properties("composite", ["summary"]) == {"summary": {"type": "object"}}


def memo_doc(**overrides):
    doc = {
        "memo_type": "evidence_memo",
        "subject": {"scope": "ticker", "code": "600519.SH", "as_of": "2026-11-19"},
        "claims": [
            {
                "id": "ev_1",
                "topic": "financials",
                "statement": "最近报告期营业收入 100 亿元 [MKT]",
                "evidence_refs": ["prv:req_01"],
                "confidence": "high",
            }
        ],
        "gaps": [],
        "posture": "review-ready",
    }
    doc.update(overrides)
    return doc


def test_memo_accepts_valid_doc():
    memo.validate(memo_doc(), bundle="evidence_research")


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"claims": []}, "claims"),
        ({"posture": "ready"}, "posture"),
        ({"subject": {"scope": "fund", "code": "600519.SH", "as_of": "2026-11-19"}}, "subject.scope"),
        ({"memo_type": "macro_memo"}, "memo_type"),
    ],
)
def test_memo_rejects_invalid_shape(overrides, field):
    with pytest.raises(DomainError) as caught:
        memo.validate(memo_doc(**overrides), bundle="evidence_research")
    assert caught.value.code == "output_contract_violation"
    assert caught.value.details == {"field": field}


def test_memo_rejects_number_without_label():
    doc = memo_doc(
        claims=[
            {
                "id": "ev_1",
                "topic": "financials",
                "statement": "营业收入 100 亿元",
                "evidence_refs": ["prv:req_01"],
                "confidence": "high",
            }
        ]
    )
    with pytest.raises(DomainError) as caught:
        memo.validate(doc, bundle="evidence_research")
    assert caught.value.details["field"] == "claims[].statement"


def test_memo_rejects_duplicate_claim_id():
    claim = {
        "id": "ev_1",
        "topic": "financials",
        "statement": "营业收入 [MKT]",
        "evidence_refs": ["prv:req_01"],
        "confidence": "high",
    }
    with pytest.raises(DomainError) as caught:
        memo.validate(memo_doc(claims=[claim, dict(claim)]), bundle="evidence_research")
    assert caught.value.details["field"] == "claims[].id"


def test_imported_bundle_only_needs_structure():
    doc = memo_doc(memo_type="custom_memo")
    doc["claims"][0]["topic"] = "custom_topic"
    memo.validate(doc, bundle="user_imported_bundle")


def test_contracts_validate_routes_by_kind():
    composite = {"name": "evidence_research", "kind": "composite"}
    contracts.validate(composite, {"summary": "纯文本"})
    with pytest.raises(DomainError):
        contracts.validate(composite, {"memo": memo_doc(claims=[])})
    contracts.validate({"name": "report_comment", "kind": "delivery"}, {"memo": {"memo_type": "x"}})
    contracts.validate(None, {"memo": memo_doc(claims=[])})


@pytest.mark.parametrize(
    ("verdict", "ok"),
    [
        ({"status": "pass", "findings": []}, True),
        ({"status": "pass", "findings": [{"severity": "low"}]}, False),
        ({"status": "pass_with_notes", "findings": [{"severity": "high"}]}, False),
        ({"status": "request_revision", "findings": []}, False),
        ({"status": "request_revision", "findings": [{"severity": "high"}]}, True),
    ],
)
def test_review_verdict_consistency(verdict, ok):
    if ok:
        contracts.require_verdict(verdict)
    else:
        with pytest.raises(DomainError):
            contracts.require_verdict(verdict)

def test_workflow_agent_objectives_come_from_the_frozen_template():
    import yaml
    from finance_multiagent.application.research.workflows import workflow_graph

    files, _, _ = skills.pack_files("report_comment")
    template = yaml.safe_load(files["workflow.yaml"])
    graph = workflow_graph(template, template["optional_task_ids"])
    for node in graph:
        if node["kind"] == "agent":
            assert (node.get("brief") or {}).get("objective")
            assert node["brief"]["objective"] != node["task_key"]


@pytest.mark.parametrize("pack", ["financial_modeling", "financial_analysis"])
def test_growth_and_ratios_require_comparable_reporting_windows(pack, monkeypatch, tmp_path):
    import runpy

    files, _, _ = skills.pack_files(pack)
    directory = tmp_path / "scripts"
    directory.mkdir()
    for path, data in files.items():
        if path.startswith("scripts/"):
            (tmp_path / path).write_bytes(data)
    monkeypatch.syspath_prepend(str(directory))
    growth = runpy.run_path(str(directory / "growth.py"))["calculate"]
    ratio = runpy.run_path(str(directory / "ratios.py"))["calculate"]
    def item(period):
        return {"value": "100", "context": {"entity": "A", "period": period, "basis": "consolidated",
                "currency": "CNY", "unit": "元", "scale": "1"}}

    for current, previous in [("2025", "2024Q4"), ("2025H1", "2024Q2")]:
        for method in ("yoy", "cagr"):
            with pytest.raises(ValueError):
                growth(method, item(current), item(previous))
    assert growth("yoy", item("2025H1"), item("2024H1"))["value"] == "0"
    with pytest.raises(ValueError):
        ratio("gross_margin", {"revenue": item("2025"), "cost": item("2025Q4")})
    for kind, balance in [("roe", "equity"), ("roa", "assets")]:
        for suffix in ("Q2", "Q4", "H1"):
            with pytest.raises(ValueError):
                ratio(kind, {"net_profit": item("2025"+suffix), "begin_"+balance: item("2024"+suffix),
                             "end_"+balance: item("2025"+suffix)})
        quarterly_profit = item("2025")
        balances = [item("2024Q4"), item("2025Q4")]
        for entry in [quarterly_profit, *balances]:
            entry["context"]["basis"] = "consolidated_single_quarter"
        with pytest.raises(ValueError):
            ratio(kind, {"net_profit": quarterly_profit, "begin_"+balance: balances[0], "end_"+balance: balances[1]})
        assert ratio(kind, {"net_profit": item("2025"), "begin_"+balance: item("2024Q4"),
                            "end_"+balance: item("2025Q4")})["value"] == "1"
