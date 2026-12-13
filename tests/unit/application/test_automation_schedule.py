from datetime import UTC, datetime

import pytest

from finance_multiagent.shared.errors import DomainError


def test_coalesces_missed_ticks_in_local_time():
    from finance_multiagent.application.automations.schedule import ticks
    latest, following = ticks("30 8 * * 1-5", "Asia/Shanghai", datetime(2026, 11, 30, 4, tzinfo=UTC))
    assert latest == datetime(2026, 11, 30, 0, 30, tzinfo=UTC)
    assert following == datetime(2026, 12, 1, 0, 30, tzinfo=UTC)


def test_tick_on_boundary_is_due():
    from finance_multiagent.application.automations.schedule import ticks
    at = datetime(2026, 11, 30, 5, tzinfo=UTC)
    latest, following = ticks("* * * * *", "UTC", at)
    assert latest == at
    assert following == datetime(2026, 11, 30, 5, 1, tzinfo=UTC)


@pytest.mark.parametrize("expression,zone", [("* * * * * *", "UTC"), ("r(1-4) * * * *", "UTC"), ("60 0 * * *", "UTC"), ("0 8 * * *", "../bad"), ("0 0 31 2 *", "UTC")])
def test_invalid_schedule_is_domain_error(expression, zone):
    from finance_multiagent.application.automations.schedule import ticks
    with pytest.raises(DomainError) as error:
        ticks(expression, zone, datetime(2026, 11, 30, tzinfo=UTC))
    assert error.value.code == "invalid_argument"



@pytest.mark.parametrize("cadence,config,expected", [
    ("once", {"date": "2028-02-29"}, "2028-02-29T01:00:00+00:00"),
    ("monthly", {"day": 31}, "2028-03-31T01:00:00+00:00"),
    ("weekly", {"weekdays":[7, 3]}, "2028-02-06T01:00:00+00:00"),
    ("weekdays", {}, "2028-02-07T01:00:00+00:00"),
])
def test_china_schedule(cadence, config, expected):
    from types import SimpleNamespace
    from finance_multiagent.application.automations.service import _configure
    task = SimpleNamespace(run_count=0)
    _configure(task, dict(name="测试", instructions="执行", schedule_type=cadence,
                         schedule_config={"time":"09:00", **config}),
               datetime(2028, 2, 4, 2, tzinfo=UTC), creating=True)
    assert task.next_run_at == datetime.fromisoformat(expected)


def test_end_date_includes_last_day():
    from types import SimpleNamespace
    from finance_multiagent.application.automations.service import _configure
    from finance_multiagent.application.automations.schedule import occurrences
    task = SimpleNamespace(run_count=0)
    _configure(task, dict(name="测试", instructions="执行", schedule_type="daily",
                         schedule_config={"time":"23:59"}, end_type="date", end_date="2028-02-29"),
               datetime(2028, 2, 29, 1, tzinfo=UTC), creating=True)
    assert occurrences(task, task.next_run_at) == (task.next_run_at, None)


@pytest.mark.parametrize("bad", [
    {"kind":"daily_news"}, {"name":"  "}, {"instructions":""}, {"schedule_cron":"* * * * *"},
    {"schedule_config":{"time":"24:00"}}, {"schedule_type":"weekly","schedule_config":{"time":"09:00","weekdays":[]}},
    {"schedule_type":"monthly","schedule_config":{"time":"09:00","day":True}},
    {"end_type":"count","max_runs":0}, {"end_type":"date","end_date":"2027-02-29"},
])
def test_invalid_task_fields(bad):
    from finance_multiagent.application.automations.schemas import parse_spec
    with pytest.raises(DomainError):
        parse_spec(dict(name="计划", instructions="执行", schedule_type="daily", schedule_config={"time":"09:00"}) | bad)
