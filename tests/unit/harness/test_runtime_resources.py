"""Resource construction is explicit and shared; shutdown does not strand a closed manager."""
def test_sandbox_resource_can_be_closed_and_recreated_without_import_side_effects(monkeypatch):
    from finance_multiagent.composition import resources
    from finance_multiagent.infrastructure.sandbox import broker
    calls = []
    monkeypatch.setattr(broker, "close", lambda: calls.append("close"))
    first = resources.sandbox_manager()
    assert resources.sandbox_manager() is first
    resources.close_services()
    second = resources.sandbox_manager()
    assert second is not first
    assert calls == ["close"]
    resources.close_services()
