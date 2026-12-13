import pytest
import httpx
from benchmarks.memory.annotation import (
    rank_batches,
    export_review,
    import_review,
    review_sample,
)
from benchmarks.memory.providers import Metered, PRO
from benchmarks.memory.budget import Ledger, BudgetStop
from benchmarks.memory.dataset import spec
from benchmarks.memory.contracts import Query, Memory


def test_receipt_reuse_without_repeat(tmp_path, monkeypatch):
    monkeypatch.setenv("FMA_MODEL_KEY", "isolated-fixture")
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(
            200,
            json={
                "model": PRO,
                "usage": {"prompt_tokens": 111, "completion_tokens": 40},
                "choices": [
                    {"finish_reason": "stop", "message": {"content": '{"ok":true}'}}
                ],
            },
        )

    ledger = Ledger(tmp_path, spec())
    with pytest.raises(BudgetStop):
        Metered(ledger, "pilot").ask("id", PRO, "test", {})
    client = Metered(ledger, "pilot", live=True, transport=httpx.MockTransport(handler))
    for _ in range(2):
        assert client.ask("id", PRO, "test", {}) == {"ok": True}
    assert len(calls) == 1
    assert ledger.summary()["spent"] == 0.002079


def test_independent_ranking_and_audit():
    query = Query(
        query_id="q", case_id="c", query="问题", corpus_version="v1", kind="experience"
    )
    memories = [
        Memory(
            memory_id=str(i),
            revision=1,
            namespace="x",
            kind="experience",
            value=dict(
                text="t",
                situation="",
                conditions="",
                action="",
                outcome="",
                confidence=0.98,
            ),
            source_ref="s",
            visibility_ref="s",
            category="success",
        )
        for i in range(21)
    ]
    calls = []

    def ask(key, model, prompt, data):
        assert "confidence" not in str(data)
        calls.append(key)
        return {
            "items": [
                dict(
                    id=m["id"],
                    relevance=3 if model == PRO else 2,
                    harmful_if_applied=False,
                    reason="e",
                )
                for m in data["items"]
            ]
        }

    result = list(rank_batches(query, memories, ask, 42))
    assert len(calls) == 4 and len(review_sample(result, fraction=0, seed=1)) == 21
    with pytest.raises(ValueError):
        list(rank_batches(query, memories, lambda *a: dict(items=[]), 42))


def test_excel_roundtrip(tmp_path):
    x = pytest.importorskip("openpyxl")
    queue = [
        dict(item_id="m", version=1, stage="r", evidence="=danger()", allowed=["ok"])
    ]
    path = tmp_path / "audit.xlsx"
    export_review(path, queue)
    wb = x.load_workbook(path)
    assert wb.active["D2"].data_type == "s"
    wb.active["E2"] = "ok"
    wb.active["F2"] = "verified"
    wb.active["G2"] = "human"
    wb.save(path)
    assert list(import_review(path, queue, ["human"]))[0]["verdict"] == "ok"
    queue[0]["version"] = 2
    with pytest.raises(ValueError):
        list(import_review(path, queue, ["human"]))


def test_resume_preserves_pending_reviews(tmp_path):
    from benchmarks.memory.report import save_review_queue

    x = pytest.importorskip("openpyxl")
    queue = [
        dict(
            item_id="m",
            version=1,
            stage="r",
            evidence={"z": "example", "a": "sample"},
            allowed=["ok"],
        )
    ]
    save_review_queue(tmp_path, queue)
    path = tmp_path / "queue.xlsx"
    wb = x.load_workbook(path)
    wb.active["E2"] = "ok"
    wb.active["F2"] = "verified"
    wb.save(path)
    wb.close()
    from benchmarks.memory.dataset import rows

    assert (
        list(import_review(path, list(rows(tmp_path / "queue.jsonl")), ["owner"]))[0][
            "verdict"
        ]
        == "ok"
    )
    expected = path.read_bytes()
    save_review_queue(tmp_path, queue)
    with pytest.raises(ValueError, match="queue changed"):
        save_review_queue(tmp_path, [dict(queue[0], version=2)])
    assert path.read_bytes() == expected
