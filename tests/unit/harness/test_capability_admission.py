from finance_multiagent.application.research.routing import route


def features(**changes):
    return dict(intent="research", scope={}, completion="answer", dynamic=True, programmatic=True,
                missing=[], reason="research", **changes)


def test_model_features_do_not_select_an_execution_mode():
    decision = route("分析企业", classify=lambda _: features(), capabilities={"direct", "planning"})
    assert decision.status == "selected" and decision.selected_mode == "planning"
    assert decision.capabilities["profile"]["delegate"]
    assert not decision.capabilities["profile"]["ptc"]


def test_explicit_legacy_preference_does_not_trigger_mode_confirmation():
    decision = route("分析企业", classify=lambda _: features(), requested_mode="direct",
                     capabilities={"direct", "planning"})
    assert decision.status == "selected" and decision.selected_mode == "direct"
    assert not decision.capabilities["profile"]["delegate"]


def test_essential_code_unavailable_is_not_silently_downgraded():
    decision = route("必须执行程序", classify=lambda _: features(code_essential=True),
                     constraints={"no_code": True}, capabilities={"direct", "planning"})
    assert decision.status == "waiting" and decision.selected_mode is None
