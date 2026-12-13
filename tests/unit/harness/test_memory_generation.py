import pytest


def candidate(**changes):
    return {"kind":"experience", "confidence":.93, "text": "比较净利润前先核对合并口径", "situation": "多公司比较", "action": "核对口径", "outcome": "剔除不一致数据",
            "conditions": "相同会计口径", "source_event_ids": ["event-1"], "evidence_status": "unverified", **changes}


@pytest.mark.parametrize("score,expected", [(0.899, "pending"), (0.9, "accepted"), (1.0, "accepted")])
def test_intent_threshold_and_unverified_content_remain_separate(score, expected):
    from finance_multiagent.harness.capabilities.memory.intent import disposition
    assert disposition(detected=True, confidence=score, explicit=False, ambiguous=False, denied=False, threshold=.9) == expected


def test_explicit_ambiguous_and_negative_memory_requests():
    from finance_multiagent.harness.capabilities.memory.intent import disposition
    assert disposition(detected=True, confidence=.99, explicit=True, ambiguous=True, denied=False, threshold=.9) == "pending"
    assert disposition(detected=True, confidence=.99, explicit=True, ambiguous=False, denied=True, threshold=.9) == "rejected"
    assert disposition(detected=False, confidence=.1, explicit=False, ambiguous=False, denied=False, threshold=.9) == "skipped"


def test_extraction_rejects_fabricated_event_sources():
    from finance_multiagent.harness.capabilities.memory.distillation import validate_candidates
    with pytest.raises(ValueError, match="source"):
        validate_candidates([candidate(source_event_ids=["fabricated"])], {"event-1"})
    result = validate_candidates([candidate()], {"event-1"})
    assert result[0].evidence_status == "unverified"


def test_same_content_deduplicates_without_discarding_distinct_lessons():
    from finance_multiagent.harness.capabilities.memory.distillation import validate_candidates
    items = validate_candidates([candidate(), candidate(), candidate(text="缺失会计口径时不要比较")], {"event-1"})
    assert len(items) == 2


def test_explicit_request_with_uncertain_target_still_obeys_threshold():
    from finance_multiagent.harness.capabilities.memory.intent import disposition
    assert disposition(detected=True,confidence=.5,explicit=True,ambiguous=False,denied=False,threshold=.9)=='pending'
