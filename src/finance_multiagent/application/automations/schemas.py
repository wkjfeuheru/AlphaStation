"""Validated public schedule configuration, with no business-specific rules."""
from datetime import date, datetime, time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.serialization import SHANGHAI


class TaskSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    instructions: str = Field(min_length=1, max_length=10000)
    schedule_type: Literal["once", "daily", "weekdays", "weekly", "monthly"]
    schedule_config: dict
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    end_type: Literal["never", "date", "count"] = "never"
    end_date: str | None = None
    max_runs: int | None = Field(None, ge=1, le=2147483647)

    @model_validator(mode="after")
    def validate_schedule(self):
        import re
        c = self.schedule_config
        extra = {"once": {"date"}, "weekly": {"weekdays"}, "monthly": {"day"}}
        if set(c) != {"time"} | extra.get(self.schedule_type, set()):
            raise ValueError("请填写对应周期的日期和时间")
        if not isinstance(c["time"], str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", c["time"]):
            raise ValueError("请输入有效的执行时间 HH:mm")
        if self.schedule_type == "weekly":
            days = c["weekdays"]
            if not isinstance(days, list) or not days or not all(type(d) is int and 1 <= d <= 7 for d in days):
                raise ValueError("请选择星期一至星期日")
            c["weekdays"] = sorted(set(days))
        if self.schedule_type == "monthly" and not (type(c["day"]) is int and 1 <= c["day"] <= 31):
            raise ValueError("每月日期必须在 1 至 31 日之间")
        if self.schedule_type == "once" and self.end_type != "never":
            raise ValueError("单次任务无需结束条件")
        if (self.end_type == "date") != (self.end_date is not None) or (self.end_type == "count") != (self.max_runs is not None):
            raise ValueError("重复结束条件无效")
        for value in ([c["date"]] if "date" in c else []) + ([self.end_date] if self.end_date is not None else []):
            if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                raise ValueError("请输入有效日期")
            date.fromisoformat(value)
        return self

    def end_at(self):
        if self.end_date:
            return datetime.combine(date.fromisoformat(self.end_date), time.max, SHANGHAI)


def parse_spec(data):
    try:
        return TaskSpec.model_validate(data)
    except ValidationError as exc:
        issue = exc.errors()[0]
        detail = issue["msg"].removeprefix("Value error, ")
        if not any("\u4e00" <= c <= "\u9fff" for c in detail):
            detail = "请检查任务名称、说明、日期和重复配置"
        raise DomainError("invalid_argument", detail) from exc
