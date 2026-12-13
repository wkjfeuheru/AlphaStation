from scripts.measure.execution_findings import findings


def test_recovery_and_red_flags_are_independent():
    result = dict(
        id="J01",
        verdict="fail",
        failures=["E05-01", "E12-01"],
        issues=[("E04-03", "c1"), ("E06-01", "c2")],
    )
    row = dict(
        triggered=True,
        observed=False,
        logical=2,
        requests=1,
        elapsed_ms=130,
        error="quota_exceeded",
        tokens=300,
        cleaned=True,
    )
    bad = findings(result, row, limits=[8, 10, 30000, 90])
    assert set(bad["rules"]) == {"R01", "R03", "R04", "R05", "R06", "R08", "R10", "R13"}
    assert bad["priority"] == "P0" and bad["first_flag"] == "c1"
    assert bad["cause"] is None


def test_missing_judge_is_not_an_agent_error():
    result = dict(id="I01", verdict="uncertain", failures=[], issues=[])
    row = dict(
        triggered=False,
        observed=False,
        logical=0,
        requests=1,
        elapsed_ms=130,
        error=None,
        tokens=300,
        cleaned=True,
        judge="uncertain",
    )
    assert findings(result, row, limits=[8, 10, 30000, 90])["rules"] == ["R14"]


def test_no_flags_for_a_clean_success():
    result = dict(id="A01", verdict="pass", failures=[], issues=[])
    row = dict(
        triggered=False,
        observed=False,
        logical=1,
        requests=1,
        elapsed_ms=130,
        error=None,
        tokens=300,
        cleaned=True,
    )
    assert findings(result, row, limits=[8, 10, 30000, 90]) is None
