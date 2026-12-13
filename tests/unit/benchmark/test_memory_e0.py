"""No network access. The intercepted HTTP layer tests the real response lifecycle."""

from collections import Counter
import httpx
import pytest
from benchmarks.memory.budget import Ledger, BudgetStop
from benchmarks.memory.dataset import spec
from benchmarks.memory.e0 import VectorTransport
from benchmarks.memory.e0_cases import CASES, delivery_error
from benchmarks.memory.e0_corpus import drafts, queries
from benchmarks.memory.e0_labels import probes
from benchmarks.memory.e0_recall import vector_cache
from finance_multiagent.infrastructure.storage.embedding import DashScope, DEFAULT_URL
from finance_multiagent.harness.capabilities.memory.prompts import embedding_text


def test_material_quotas():
    data = drafts()
    assert len(set(embedding_text(m.value) for m in data)) == 240
    assert Counter(m.category for m in data) == dict(
        success=144, failure=72, boundary=24
    )
    assert len(list(probes())) == 12 and len(queries()) == 3
    assert len(CASES) == 8
    assert [key for key, _ in CASES if delivery_error(key)] == ["F01", "F02"]


def test_rank_only_supplements_missing_once():
    from benchmarks.memory.e0_labels import complete_batch

    calls = []

    def ask(key, model, prompt, material):
        ids = [x["id"] for x in material["items"]]
        calls.append(ids)
        return dict(
            items=[
                dict(id=ids[0], relevance=2, harmful_if_applied=False, reason="fits")
            ]
        )

    ids = list("abcdefgh")
    result, stats = complete_batch(
        ask, "pro", ["rank", "q", 0], dict(query="q", items=[dict(id=i) for i in ids])
    )
    assert calls == [ids, ids[1:6], ids[6:]]
    assert set(result) == set("abg")
    assert stats["unresolved"] == list("cdefh")


def test_batch_and_single_usage(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path, spec())
    requests = []

    def request(self, req):
        import json

        n = len(json.loads(req.content)["input"])
        requests.append(n)
        return httpx.Response(
            200,
            json={
                "usage": {"total_tokens": 10 * n},
                "model": "text-embedding-v4",
                "data": [
                    {"index": i, "embedding": [float(i + 1)] * 64}
                    for i in reversed(range(n))
                ],
            },
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", request)
    provider = DashScope(
        DEFAULT_URL, "fixture", dimensions=64, transport=VectorTransport(ledger)
    )
    for _ in range(2):
        data = drafts()[:12]
        cache = vector_cache(data, provider)
        assert cache.embed(embedding_text(data[7].value)) == [8.0] * 64
        assert provider.embed("other") == [1.0] * 64
    assert requests == [10, 2, 1]
    assert ledger.summary()["spent"] == 0.000065


def test_vector_failure_keeps_reservation(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path, spec())
    attempts = []

    def bad(self, req):
        attempts.append(1)
        return httpx.Response(503)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", bad)
    provider = DashScope(
        DEFAULT_URL, "fixture", dimensions=64, transport=VectorTransport(ledger)
    )
    for _ in range(2):
        with pytest.raises(BudgetStop):
            provider.embed("error")
    assert ledger.summary()["blocking"] == 1 and len(attempts) == 1


def test_unknown_label_request_is_logged_and_never_supplemented(tmp_path, monkeypatch):
    from benchmarks.memory.e0_labels import complete_batch, REVIEW
    from benchmarks.memory.providers import Metered
    from benchmarks.memory.dataset import parse

    monkeypatch.setenv("DASHSCOPE_API_KEY", "secret-fixture")
    ledger = Ledger(tmp_path, spec())
    requests = []

    def fail(request):
        requests.append(request)
        return httpx.Response(403, text="sensitive response")

    provider = Metered(ledger, "pilot", live=True, transport=httpx.MockTransport(fail))
    for _ in range(2):
        with pytest.raises(BudgetStop):
            complete_batch(
                provider.ask,
                REVIEW,
                ["rank", "q", 0],
                dict(query="q", items=[dict(id="a")]),
            )
    assert len(requests) == 1 and ledger.summary()["blocking"] == 1
    (log,) = (tmp_path / "usage").glob("unknown-*.json")
    info = parse(log.read_text(encoding="utf8"))
    assert info["exception"] == "HTTPStatusError" and info["http_status"] == 403
    assert "secret-fixture" not in str(info) and "sensitive" not in str(info)


def test_glm_review_keeps_pro_requests_and_bills_reasoning_once(tmp_path, monkeypatch):
    from benchmarks.memory.providers import Metered, REVIEW, PRO
    import json

    monkeypatch.setenv("DASHSCOPE_API_KEY", "unused")
    monkeypatch.setenv("FMA_MODEL_KEY", "unused")
    ledger = Ledger(tmp_path, spec())
    sent = []

    def post(request):
        body = json.loads(request.content)
        sent.append((request.url.host, body))
        return httpx.Response(
            200,
            json=dict(
                model=body["model"],
                usage=dict(
                    prompt_tokens=1000,
                    completion_tokens=500,
                    completion_tokens_details=dict(reasoning_tokens=200),
                ),
                choices=[
                    dict(finish_reason="stop", message=dict(content='{"items":[]}'))
                ],
            ),
        )

    client = Metered(ledger, "pilot", live=True, transport=httpx.MockTransport(post))
    for _ in range(2):
        client.ask("case", REVIEW, "JSON", {})
    assert len(sent) == 1
    host, body = sent[0]
    assert host == "dashscope.aliyuncs.com" and body["model"] == "glm-5.4"
    assert body["reasoning_effort"] == "low" and body["max_tokens"] == 4096
    assert "enable_thinking" not in body and "temperature" not in body
    assert ledger.summary()["spent"] == 0.022
    client.ask("case", PRO, "JSON", {})
    host, body = sent[1]
    assert host == "api.deepseek.com" and body["thinking"] == {"type": "disabled"}
    assert body["temperature"] == 0 and body["max_tokens"] == 2048
    with pytest.raises(BudgetStop):
        client.ask("large", REVIEW, "JSON", {}, limit=4097)
    assert len(sent) == 2


def test_judge_followup_uses_fresh_probes_and_tighter_budget(tmp_path):
    from benchmarks.memory.budget import units
    from benchmarks.memory.providers import REVIEW

    original = list(probes())
    fresh = list(probes(followup=True))
    assert len(fresh) == 12
    for ix in (lambda r: r[0], lambda r: r[1][0]["payload"]["situation"]):
        assert not set(map(ix, original)).intersection(map(ix, fresh))
    ledger = Ledger(tmp_path, spec())
    ledger.carry_unknown_pilot("history", 1)
    ledger.pilot_ceiling = units("1.02")
    ledger.reserve("pilot", "a", REVIEW, "hash", 1000, 400)
    with pytest.raises(BudgetStop, match="follow-up"):
        ledger.reserve("pilot", "b", REVIEW, "hash", 1000, 400)
    ledger.settle("a", 50, 10, "receipt")
    ledger.reserve("pilot", "b", REVIEW, "hash", 1000, 400)
    assert ledger.summary()["pilot"] < 1.02


def test_original_rank_replay_keeps_prompt_and_only_amends_missing():
    from benchmarks.memory.e0_labels import complete_batch, RANK, COMPLETE_RANK

    seen = []

    def ask(tag, model, prompt, data):
        seen.append((prompt, [i["id"] for i in data["items"]]))
        return {
            "items": [
                dict(
                    id=data["items"][0]["id"],
                    relevance=0,
                    harmful_if_applied=False,
                    reason="unrelated",
                )
            ]
        }

    _, stats = complete_batch(
        ask,
        "model",
        ["rank", "q", 0],
        dict(query="q", items=[dict(id="x"), dict(id="y")]),
        original=True,
    )
    assert seen == [(RANK, ["x", "y"]), (COMPLETE_RANK, ["y"])]
    assert stats["unresolved"] == []
