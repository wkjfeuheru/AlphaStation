from datetime import UTC, datetime

import pytest

from finance_multiagent.core.domain import DomainError


def test_coalesces_missed_ticks_in_local_time():
    from finance_multiagent.automation.automation_schedule import ticks
    latest, following = ticks("30 8 * * 1-5", "Asia/Shanghai", datetime(2026, 11, 30, 4, tzinfo=UTC))
    assert latest == datetime(2026, 11, 30, 0, 30, tzinfo=UTC)
    assert following == datetime(2026, 12, 1, 0, 30, tzinfo=UTC)


def test_tick_on_boundary_is_due():
    from finance_multiagent.automation.automation_schedule import ticks
    at = datetime(2026, 11, 30, 5, tzinfo=UTC)
    latest, following = ticks("* * * * *", "UTC", at)
    assert latest == at
    assert following == datetime(2026, 11, 30, 5, 1, tzinfo=UTC)


@pytest.mark.parametrize("expression,zone", [("* * * * * *", "UTC"), ("r(1-4) * * * *", "UTC"), ("60 0 * * *", "UTC"), ("0 8 * * *", "../bad"), ("0 0 31 2 *", "UTC")])
def test_invalid_schedule_is_domain_error(expression, zone):
    from finance_multiagent.automation.automation_schedule import ticks
    with pytest.raises(DomainError) as error:
        ticks(expression, zone, datetime(2026, 11, 30, tzinfo=UTC))
    assert error.value.code == "invalid_argument"

