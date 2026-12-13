import json

import httpx
import pytest

from finance_multiagent.shared.errors import DomainError


def test_dashscope_uses_scoped_endpoint_and_validates_response_dimensions():
    from finance_multiagent.infrastructure.storage.embedding import DashScope

    def send(request):
        assert str(request.url) == "https://example.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/embeddings"
        assert request.headers["authorization"] == "Bearer fixture"
        assert json.loads(request.content) == {
            "model":"text-embedding-v4","input":["港股市场"],"encoding_format":"float","dimensions":64
        }
        return httpx.Response(200, json={"model":"text-embedding-v4","data":[{"index":0,"embedding":[1.0]*63}]})
    provider = DashScope("https://example.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", "fixture",
                         dimensions=64, transport=httpx.MockTransport(send))
    with pytest.raises(DomainError, match="维度"):
        provider.embed("港股市场")


def test_financekb_keeps_per_hit_positions_and_marks_missing_versions():
    from finance_multiagent.application.sources.observations import normalize_result

    output = normalize_result("financekb", "search_research", {"hits":[
        {"id":"a","source":"unit-test","chunk":"甲","start_page":2,"end_page":3,"doc_version":"v1"},
        {"id":"b","chunk":"乙","start_page":0,"end_page":0}]})
    assert output.status == "ok"
    first, second = output.items
    assert first["locator"] == {"chunk_id":"a","start_page":2,"end_page":3}
    assert first["source_version"] == "v1"
    assert second["locator"] == {"chunk_id":"b"}
    assert second["source_version"] is None
    assert "source_version" in second["missing"]


def test_financekb_separates_empty_unavailable_and_historical_clock():
    from finance_multiagent.application.sources.observations import normalize_result

    assert normalize_result("financekb-market","get_ohlcv",{"available":False,"reason":"not_ready"}).status == "unavailable"
    assert normalize_result("financekb-market","get_ohlcv",{"available":True,"items":[]}).status == "empty"
    result = normalize_result("financekb-fundamentals","get_financial_statements",{
        "available":True,"as_of":"2026-01-05","items":[{"report_date":"2025-09-30","roe":0.1}]
    })
    assert result.items[0]["period"] == "2025-09-30"
    assert result.items[0]["known_at"] is None


def test_context_reconstruction_removes_only_whole_tool_transactions():
    from finance_multiagent.harness.core.messages import AIMessage
    from finance_multiagent.harness.core.messages import HumanMessage
    from finance_multiagent.harness.core.messages import ToolMessage
    from finance_multiagent.harness.capabilities.context.history import model_history

    old = [HumanMessage("旧指令"),AIMessage(content="",tool_calls=[{"name":"quote","id":"done","args":{}}]),
           ToolMessage("已保存结果",tool_call_id="done")]
    latest = [HumanMessage("本轮目标"),AIMessage(content="",tool_calls=[{"name":"quote","id":"pending","args":{}}])]
    assert model_history(old + latest, budget=200, shrink=True) == latest
    with pytest.raises(DomainError):
        model_history(old + latest, budget=1, shrink=True)


def test_cloud_embedding_input_blocks_unredacted_sensitive_text():
    from finance_multiagent.infrastructure.storage.embedding import safe_text
    assert "test-key" not in safe_text("讨论口径\napi_key=test-key")
    assert "user@example.com" not in safe_text("联系人 user@example.com；使用工作区研究方法")


def test_document_id_preserves_identity_but_marks_missing_passage():
    from finance_multiagent.application.sources.observations import normalize_result

    hit = {"doc_id": "annual-1", "doc_version": "v1", "source": "issuer", "text": "报告正文"}
    missing, located = normalize_result("financekb", "search_research", {"hits": [
        hit, {**hit, "chunk_id": "section-1"}]}).items
    assert missing["locator"] == {"doc_id": "annual-1"}
    assert "locator" in missing["missing"]
    assert "locator" not in located["missing"]


def test_legacy_document_locator_limitation_is_visible_to_result_readers():
    from types import SimpleNamespace
    from uuid import uuid4
    from finance_multiagent.application.provenance.evidence import public_item
    from finance_multiagent.application.delivery.results.service import source_fields

    item = SimpleNamespace(id=uuid4(), file_id=None, provenance_id=None,
                           metadata_json={"kind": "document", "locator": {"doc_id": "old"}, "missing": []})
    view = public_item(None, item)
    assert "locator" in view["missing"]
    assert "locator" in source_fields(view)["missing"]
    assert "locator" in source_fields({"locator": {"response": "prv_test"}})["missing"]


def test_document_paragraph_survives_adaptation_review_and_export():
    from finance_multiagent.application.sources.observations import normalize_result
    from finance_multiagent.application.delivery.results.quality import Claim
    from finance_multiagent.application.delivery.results.quality import check_claim
    from finance_multiagent.application.delivery.results.service import safe_source_value

    item, = normalize_result("financekb", "search_research", {"hits": [
        {"doc_id": "doc", "paragraph": 4, "text": "来自第四段"}]}).items
    claim = Claim(key="trend", kind="analysis", text="趋势说明", evidence=["ev_part"])
    assert check_claim(claim, {"ev_part": item}, {})["outcome"] == "passed"
    assert safe_source_value(item["locator"]) == {"doc_id": "doc", "paragraph": 4}
