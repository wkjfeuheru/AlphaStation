import pytest

from finance_multiagent.core.domain import DomainError


def features(dynamic=False, programmatic=False, missing=None):
    return dict(intent="research", scope={"symbols": ["AAA"]},
                completion="保留引用的结果", dynamic=dynamic,
                programmatic=programmatic, missing=missing or [],
                reason="给定任务特征")


@pytest.mark.parametrize(("dynamic", "programmatic", "expected"), [
    (False, False, "direct"), (True, False, "planning"),
    (False, True, "ptc"), (True, True, "hybrid"), (None, True, "planning"),
])
def test_mode_matrix(dynamic, programmatic, expected):
    from finance_multiagent.services.request_router import route
    decision = route("执行指定研究", classify=lambda _: features(dynamic, programmatic),
                     capabilities={"planning", "direct", "ptc", "hybrid"})
    assert (decision.selected_mode, decision.status) == (expected, "selected")


def test_rule_path_still_checks_capabilities():
    from finance_multiagent.services.request_router import route
    decision = route("查600519.SH最新股价", capabilities={"planning"},
                     classify=lambda _: pytest.fail("rule should resolve input"))
    assert decision.candidate == "direct" and decision.status == "waiting"


def test_clarification_and_explicit_switch_are_distinct():
    from finance_multiagent.services.request_router import route
    caps = {"planning", "direct"}
    need_symbol = route("分析公司财报", classify=lambda _: features(missing=["公司"]), capabilities=caps)
    wrong_mode = route("比较证据后决定下一步", requested_mode="direct",
                       classify=lambda _: features(True), capabilities=caps)
    assert need_symbol.status == "clarify"
    assert wrong_mode.status == "confirm" and wrong_mode.candidate == "planning"


def test_fallback_requires_equivalence_and_does_not_bypass_no_code():
    from finance_multiagent.services.request_router import route
    decision = route("比较固定口径数据", classify=lambda _: features(False, True),
                     constraints={"no_code": True}, capabilities={"direct", "planning", "ptc"},
                     alternative=lambda *_: ("direct", "equivalent"))
    assert (decision.selected_mode, decision.candidate) == ("direct", "ptc")
    waiting = route("比较固定口径数据", classify=lambda _: features(False, True),
                    capabilities={"direct", "planning"})
    assert waiting.status == "waiting" and waiting.selected_mode is None


def test_format_repair_once_and_transport_failure_distinct():
    from finance_multiagent.services.request_router import route
    calls = []
    def classify(payload):
        calls.append(payload)
        return {}
    assert route("研究产业", classify=classify, capabilities={"planning"}).status == "invalid_output"
    assert len(calls) == 2 and calls[-1]["repair"]
    def offline(_):
        raise DomainError("upstream_unavailable", "offline")
    assert route("研究产业", classify=offline, capabilities={"planning"}).status == "model_unavailable"


def test_reference_resolution_gets_conversation_and_attachment_metadata():
    from finance_multiagent.services.request_router import route
    def classifier(payload):
        assert payload['context'] == ['前文已指定 600519.SH']
        assert payload['attachments'] == [{'file_id':'file_example', 'name':'公开财报.pdf'}]
        return features()
    decision = route('分析刚才那家公司的指定指标', classify=classifier,
                     capabilities={'direct'}, context=['前文已指定 600519.SH'],
                     attachments=[{'file_id':'file_example', 'name':'公开财报.pdf'}])
    assert decision.selected_mode == 'direct'


def test_unavailable_sandbox_can_propose_scope_preserving_alternative_for_confirmation():
    from finance_multiagent.services.request_router import route
    decision = route('跨表批量整理', classify=lambda _: features(False, True), capabilities={'planning'},
                     alternative=lambda *_: ('planning', 'requires_confirmation'))
    assert decision.status == 'confirm' and decision.candidate == 'planning' and decision.selected_mode is None

