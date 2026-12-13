import pytest
from finance_multiagent.harness.capabilities.memory import prompts, keys


def test_metadata_never_enters_context_or_embedding():
    row = dict(
        kind="experience",
        text="摘要",
        situation="季度比较",
        conditions="同口径",
        action="核对年度",
        outcome="发现不可比",
        source_event_ids=["private-marker"],
        confidence=0.93,
        evidence_status="observed",
    )
    for text in [prompts.render(row), prompts.embedding_text(row)]:
        assert all(row[key] in text for key, _ in prompts.LABELS)
        assert "private-marker" not in text
    assert "0.93" not in prompts.embedding_text(row)
    assert "0.93" in prompts.render(row)


def test_canonical_keys():
    assert keys.canonical("回答长度") == keys.canonical("response.length") == "response.detail_level"
    with pytest.raises(ValueError):
        keys.canonical("../workspace")


def test_structured_recall_is_atomic_and_favors_preferences():
    import asyncio
    from types import SimpleNamespace
    from finance_multiagent.harness.capabilities.memory.middleware import MemoryMiddleware
    from finance_multiagent.harness.capabilities.context.service import allocate
    from finance_multiagent.harness.core.contracts import ModelRequest

    rows = [
        dict(
            kind="experience",
            id="2",
            text="核对",
            situation="财报",
            action="检查",
            outcome="不匹配",
            conditions="同期间",
            source_event_ids=["private-source"],
        ),
        dict(kind="preference", id="1", key="response.language", text="中文"),
    ]

    async def run():
        service = MemoryMiddleware(SimpleNamespace(recall=lambda context: rows))
        await service.before_agent(None, None)

        async def handler(request):
            return request.fragments

        return await service.wrap_model_call(ModelRequest(messages=[], tools=[]), handler)

    fragments = asyncio.run(run())

    def select(budget):
        return allocate(fragments, [], budget=budget, cost=lambda item: 1, prepare_history=lambda *args: [])

    assert "中文" in select(1)[0]["content"]
    assert all(v in select(2)[1]["content"] for v in ["财报", "同期间", "检查", "不匹配"])
    assert "private-source" not in str(select(2))


def test_long_embedding_keeps_effect_and_excludes_metadata():
    text = prompts.embedding_text(
        dict(
            text="a" * 1000,
            conditions="b" * 300,
            situation="c" * 300,
            action="d" * 300,
            outcome="e" * 300,
            source_event_ids=["private-marker"],
        )
    )
    assert len(text) <= 1500 and text.endswith("e" * 300) and "private-marker" not in text
    with pytest.raises(ValueError):
        keys.canonical("permission.shell")
