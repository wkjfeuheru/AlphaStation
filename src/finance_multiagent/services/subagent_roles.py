"""Load and validate the shipped role definitions before exposing their capabilities."""
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..core.domain import DomainError
from finance_multiagent.data.financekb import DOMAINS
from finance_multiagent.services.task_graph import digest, require

ROLE_FILE = Path(__file__).resolve().parents[1] / "agent/prompts/subagents/roles.json"
ROLES = frozenset({"data_researcher", "financial_analyst", "industry_analyst", "valuation_analyst",
                   "quantitative_analyst", "reviewer", "risk"})
REVIEW = frozenset({"reviewer", "risk"})
LOCAL = frozenset({"artifact.read", "artifact.write", "evidence.read", "review.check", "python.execute"})
# Exact read-only operations reviewed for the S3 registry. Connector discovery alone grants nothing.
REMOTE = frozenset({"fuyao::get_realtime_quote", "fuyao::get_ohlcv", "fuyao::get_financial_statement",
                    "fuyao::get_macro_indicators"}) | frozenset(
    f"{source}::{tool}" for source,tools in DOMAINS.items() for tool in tools)


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tools: list[str] | None = Field(default=None, max_length=50)
    skills: list[str] | None = Field(default=None, max_length=20)
    deny: list[str] = Field(default_factory=list, max_length=70)


class Definition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=1000)
    instructions_ref: str
    instructions: str = Field(min_length=1, max_length=4000)
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    enabled: bool
    tools: tuple[str, ...]
    skills: tuple[str, ...]

    @property
    def fingerprint(self):
        return digest(self.model_dump(mode="json", exclude={"enabled"}))


def _load_definition(row):
    require(isinstance(row, dict) and row.get("id") in ROLES,
            "contract_violation", "无效的静态角色标识")
    ref = row.get("instructions_ref")
    require(ref == f"{row['id']}.md" and "instructions" not in row,
            "contract_violation", "角色须引用自己的提示词模板")
    path = ROLE_FILE.parent / ref
    require(path.resolve().parent == ROLE_FILE.parent.resolve() and not path.is_symlink(),
            "contract_violation", "角色提示词模板路径无效")
    prompt = path.read_text(encoding="utf-8").strip()
    return Definition.model_validate({**row, "instructions": prompt})


def catalog():
    try:
        definitions = [_load_definition(row) for row in json.loads(ROLE_FILE.read_text(encoding="utf-8"))]
    except (OSError, ValidationError, ValueError, TypeError) as exc:
        raise DomainError("capability_unavailable", "静态角色目录未通过发布校验") from exc
    roles = {r.id: r for r in definitions}
    require(len(definitions) == len(ROLES) and roles.keys() == ROLES, "contract_violation", "七个静态角色须各发布一次")
    from .skills import CATALOG
    for role in roles.values():
        seen = set(role.tools)
        require(role.instructions.strip() and len(seen) == len(role.tools) and seen <= LOCAL | REMOTE,
                "contract_violation", "角色工具白名单无效")
        require((role.id == "quantitative_analyst") == ("python.execute" in seen)
                and (role.id == "reviewer") == ("review.check" in seen)
                and not (role.id in REVIEW and seen.intersection(REMOTE)),
                "contract_violation", "角色职责与工具白名单冲突")
        for skill in role.skills:
            require(skill in CATALOG and role.id in CATALOG[skill][1],
                    "contract_violation", "角色方法白名单与 Skill 注册配置不一致")
    return roles


def active(role_id, fingerprint=None):
    role = catalog().get(role_id)
    require(role is not None, "not_found", "预定义角色不存在")
    require(role.enabled and (fingerprint is None or fingerprint == role.fingerprint),
            "capability_unavailable", "角色已撤销或发布版本已变化")
    return role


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


def card(role):
    return {"role_id": role.id, "name": role.name, "description": role.description,
            "version": role.version, "fingerprint": role.fingerprint, "enabled": role.enabled}

