"""Explicit role grants may only narrow registered capabilities."""
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from ....shared.errors import DomainError, require

class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tools: list[str] | None = Field(default=None, max_length=50)
    skills: list[str] | None = Field(default=None, max_length=20)
    deny: list[str] = Field(default_factory=list, max_length=70)

def narrow(role, payload):
    try:
        grant = Grant.model_validate(payload or {})
    except ValidationError as exc:
        raise DomainError("contract_violation", "任务授权字段不符合约定") from exc
    denied = set(grant.deny)
    result = {}
    for key in ("tools", "skills"):
        allowed, selected = set(getattr(role, key)), getattr(grant, key)
        require(selected is None or set(selected) <= allowed, "permission_denied", "任务授权超出角色白名单")
        result[key] = sorted((allowed if selected is None else set(selected)) - denied)
    return result
