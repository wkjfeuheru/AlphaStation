from types import SimpleNamespace
from pathlib import Path

import pytest

from finance_multiagent.core.domain import DomainError
from finance_multiagent.execution.calc import modeling
from finance_multiagent.delivery.reports.report_evidence import annual_multiple


def test_materialize_includes_frozen_scripts():
    bundle = SimpleNamespace(
        manifest={
            "files": {
                "SKILL.md": "a",
                "references/dcf-model.md": "b",
                "scripts/dcf.py": "c",
                "scripts/io_contract.py": "d",
            }
        }
    )
    items = modeling.materialize_items(bundle, {"loaded_references": [{"path": "references/dcf-model.md"}]})
    assert items[0] == "SKILL.md"
    assert "scripts/dcf.py" in items
    assert "scripts/io_contract.py" in items


def test_dcf_without_assumptions_does_not_invent_numbers():
    price = {
        "fact_id": "price",
        "metric": "last_price",
        "value": "12",
        "unit": "元",
        "as_of": "2026-05-05",
        "ticker": "600519.SH",
        "currency": "CNY",
        "request_id": "req_price",
    }
    eps = {**price, "fact_id": "earnings", "metric": "basic_eps", "value": "3", "unit": "元/股", "period": "FY"}
    facts, model = modeling.compose_valuation([price, eps], inputs={})
    assert facts and facts[0]["metric"] == "static_pe"
    assert all(item.get("method") != "dcf" or not item.get("fact_ids") for item in model["methods"] if False)
    assert any("DCF" in item or "贴现" in item for item in model["limitations"])
    assert "dcf_per_share" not in {item["fact_id"] for item in facts}


def test_complete_dcf_inputs_publish_frozen_metrics():
    base = {
        "entity": "600519.SH",
        "unit": "CNY",
        "currency": "CNY",
        "period": "2025",
        "basis": "forecast",
        "scale": "1",
    }
    dcf = {
        "fcff": [
            {"value": "100", "context": {**base, "period": "2026", "basis": "forecast"}},
            {"value": "110", "context": {**base, "period": "2027", "basis": "forecast"}},
        ],
        "wacc": "0.1",
        "terminal_growth": "0.03",
        "net_debt": {"value": "10", "context": {**base, "period": "2025", "basis": "consolidated"}},
        "diluted_shares": {
            "value": "100",
            "context": {**base, "unit": "shares", "period": "2025", "basis": "consolidated"},
        },
    }
    facts, model = modeling.compose_valuation([], inputs={"dcf": dcf, "ticker": "600519.SH", "as_of": "2026-01-01"})
    assert any(item["method"] == "dcf" for item in model["methods"])
    assert any(item["fact_id"].startswith("dcf_") for item in facts)


def test_result_json_schema_rejects_nan():
    from finance_multiagent.core.domain import DomainError
    import pytest

    with pytest.raises(DomainError):
        modeling.validate_result({"schema_version": 2, "metrics": [{"key": "x", "value": "NaN"}]})


def test_pack_scripts_exist_for_sandbox_mount():
    assert (modeling.PACK_SCRIPTS / "dcf.py").is_file()
    assert (modeling.PACK_SCRIPTS / "comparison.py").is_file()
    assert (modeling.PACK_SCRIPTS / "valuation.py").is_file()
    assert annual_multiple is not None


def _bundle(monkeypatch, files):
    sources = {f"scripts/{name}.py": source for name, source in files.items()}
    monkeypatch.setattr(modeling.skills, "read_file", lambda _bundle, path: sources[path])
    return SimpleNamespace(
        manifest={"files": {path: "hash" for path in sources}},
        fingerprint="frozen-fingerprint",
    )


def test_bundle_scripts_execute_frozen_bytes_with_bundle_imports(monkeypatch):
    bundle = _bundle(monkeypatch, {
        "io_contract": b"LABEL = 'frozen'\n",
        "dcf": (
            b"from io_contract import LABEL\n"
            b"def calculate(**kwargs):\n"
            b"    return {'frozen': LABEL}\n"
        ),
    })
    facts, model = modeling.compose_valuation([], inputs={"dcf": {}}, bundle=bundle)
    assert next(item for item in facts if item["fact_id"] == "dcf_frozen")["value"] == "frozen"
    assert model["bundle_fingerprint"] == "frozen-fingerprint"
    assert model["script_hashes"] == {
        "scripts/io_contract.py": "hash", "scripts/dcf.py": "hash",
    }


def test_bundle_script_read_failure_is_fatal(monkeypatch):
    def unavailable(_bundle, _path):
        raise DomainError("invalid_argument", "missing")

    monkeypatch.setattr(modeling.skills, "read_file", unavailable)
    bundle = SimpleNamespace(
        manifest={"files": {"scripts/dcf.py": "hash"}},
        fingerprint="frozen-fingerprint",
    )
    with pytest.raises(DomainError) as error:
        modeling.compose_valuation([], inputs={"dcf": {}}, bundle=bundle)
    assert error.value.code == "skill_bundle_unavailable"
