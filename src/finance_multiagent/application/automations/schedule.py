"""Compute occurrences in the rule's timezone; persist UTC instants."""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter

from finance_multiagent.shared.errors import DomainError


def ticks(expression: str, timezone: str, stamp: datetime) -> tuple[datetime, datetime]:
    if not isinstance(expression, str) or len(expression) > 128 or len(expression.split()) != 5:
        raise DomainError("invalid_argument", "请输入五段式 cron（分、时、日、月、周）")
    if any(field.lower().startswith("r") for field in expression.split()):
        raise DomainError("invalid_argument", "cron 触发时间必须确定，不能使用随机字段")
    try:
        minute = stamp.astimezone(ZoneInfo(timezone)).replace(second=0, microsecond=0)
        anchor = (minute.astimezone(UTC) + timedelta(seconds=1)).astimezone(minute.tzinfo)
        # get_prev excludes its anchor. Advance a second so a tick at this minute is due.
        previous = croniter(expression, anchor, max_years_between_matches=12).get_prev(datetime)
        following = croniter(expression, minute, max_years_between_matches=12).get_next(datetime)
        return previous.astimezone(UTC), following.astimezone(UTC)
    except (ValueError, KeyError, TypeError, OverflowError, ZoneInfoNotFoundError) as exc:
        raise DomainError("invalid_argument", "cron 或时区无效，请检查能否生成有效的触发时间") from exc



def occurrences(row, stamp):
    """Return the latest occurrence and the next one, both in UTC."""
    config = row.schedule_config
    if row.schedule_type == "once":
        local = datetime.fromisoformat(config["date"] + "T" + config["time"]).replace(tzinfo=ZoneInfo(row.timezone))
        at = local.astimezone(UTC)
        return (at, None) if at <= stamp else (None, at)
    hour, minute = config["time"].split(":")
    weekday = "*"
    if row.schedule_type == "weekdays":
        weekday = "1-5"
    elif row.schedule_type == "weekly":
        weekday = ",".join(str(d % 7) for d in config["weekdays"])
    day = config.get("day", "*")
    latest, following = ticks(f"{minute} {hour} {day} * {weekday}", row.timezone, stamp)
    return latest, None if row.end_at and following > row.end_at else following
