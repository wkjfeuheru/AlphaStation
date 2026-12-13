import pytest

from finance_multiagent.application.sources.normalize import normalize_invocation
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.provenance.writer import release_result


def test_live_mcp_envelopes_keep_document_locator_and_snapshot_time():
    def record(server, raw):
        return normalize_invocation(server_id=server, original_name="lookup", params={}, raw=raw, endpoint="test")

    hit = record("financekb", {"items": [{"source": "report.pdf", "id": "fragment", "content": "摘录"}]})
    assert (hit["locator"], hit["snippet"]) == ("doc_id=report.pdf;chunk_id=fragment", "摘录")
    snapshot = record("fuyao", {"data": {"timestamp": 1727654400000, "item": [{"last_price": 10}]}})
    assert snapshot["as_of"] == "2024-09-30T00:00:00+00:00"


def test_fuyao_snapshot_records_service_tool_time_and_hash():
    record = normalize_invocation(
        server_id="fuyao", original_name="get_realtime_quote",
        params={"symbol": "600519.SH", "token": "secret-value"},
        raw={"price": 1400.5, "unit": "CNY", "as_of": "2026-11-20"},
        endpoint="https://mcp.example/fuyao",
    )
    assert record["source"] == "fuyao"
    assert record["tool"] == "fuyao::get_realtime_quote"
    assert record["pit_quality"] == "snapshot_only"
    assert "快照" in record["warnings"][0]
    assert record["as_of"] == "2026-11-20"
    assert record["fetched_at"]
    assert len(record["result_hash"]) == 64
    assert "secret-value" not in str(record["params_redacted"])
    assert record["params_redacted"]["symbol"] == "600519.SH"


def test_financekb_record_keeps_document_locator_and_excerpt():
    record = normalize_invocation(
        server_id="financekb", original_name="kb.search",
        params={"query": "贵州茅台 2024 年报"},
        raw={"hits": [{"doc_id": "doc_1", "chunk_id": "chk_9", "text": "营业收入 1708 亿元"}]},
        endpoint="https://mcp.example/kb",
    )
    assert record["pit_quality"] == "not_applicable"
    assert record["locator"] == "doc_id=doc_1;chunk_id=chk_9"
    assert "1708" in record["snippet"]
    assert record["fetched_at"]


def test_unrecorded_result_is_not_returned_as_verified():
    record = {"source": "fuyao", "result_hash": "abc"}

    def fail(_record):
        raise RuntimeError("database unavailable")

    with pytest.raises(DomainError) as caught:
        release_result(record, fail)
    assert caught.value.code == "internal_error"
    assert "未经记录" in caught.value.message


def test_cache_hit_still_needs_a_new_provenance_row():
    seen = []

    def writer(record):
        seen.append(record)
        return "prv_1"

    released = release_result({"source": "fuyao", "cache_hit": True, "result_hash": "abc"}, writer)
    assert released["provenance_id"] == "prv_1"
    assert seen[0]["cache_hit"] is True


def test_cache_key_is_isolated_by_workspace_and_as_of():
    from finance_multiagent.application.sources.normalize import cache_key
    left = cache_key("ws_a", "fuyao::get_realtime_quote", {"symbol": "600519.SH"}, "2026-11-20")
    right = cache_key("ws_b", "fuyao::get_realtime_quote", {"symbol": "600519.SH"}, "2026-11-20")
    other_day = cache_key("ws_a", "fuyao::get_realtime_quote", {"symbol": "600519.SH"}, "2026-11-21")
    assert left != right
    assert left != other_day
    assert left == cache_key("ws_a", "fuyao::get_realtime_quote", {"symbol": "600519.SH"}, "2026-11-20")
