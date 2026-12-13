from finance_multiagent.harness.runtime.event_replay import deliver


def test_reconnect_fills_persistent_events_without_gaps_or_duplicates():
    replay = [
        {"seq": 4, "event": "turn.started", "persistent": True},
        {"seq": 5, "event": "tool.call", "persistent": True},
    ]
    live = [
        {"seq": 5, "event": "tool.call", "persistent": True},
        {"seq": None, "event": "agent.token", "persistent": False, "delta": "1400"},
        {"seq": 6, "event": "tool.result", "persistent": True},
        {"seq": 8, "event": "turn.completed", "persistent": True},
    ]
    store = {7: {"seq": 7, "event": "budget.warning", "persistent": True}}
    frames, cursor = deliver(3, replay, live, store.get)
    assert [frame["seq"] for frame in frames if frame["persistent"]] == [4, 5, 6, 7, 8]
    assert [frame["event"] for frame in frames] == [
        "turn.started", "tool.call", "agent.token", "tool.result", "budget.warning", "turn.completed",
    ]
    assert cursor == 8


def test_live_tokens_do_not_advance_the_replay_cursor():
    frames, cursor = deliver(0, [], [
        {"seq": None, "event": "agent.token", "persistent": False, "delta": "正在"},
        {"seq": None, "event": "agent.token", "persistent": False, "delta": "查询"},
    ], lambda _seq: None)
    assert cursor == 0
    assert [frame["delta"] for frame in frames] == ["正在", "查询"]
    assert all("id" not in frame for frame in frames)
