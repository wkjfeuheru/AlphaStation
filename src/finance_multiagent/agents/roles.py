"""Load and validate the shipped role definitions before exposing their capabilities."""
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..shared.errors import DomainError
from ..shared.errors import require
from ..shared.serialization import digest
from ..harness.tools.workspace import RESIDENT_TOOL_NAMES

ROLE_FILE = Path(__file__).resolve().parent / "resources/prompts/subagents/roles.json"
ROLES = frozenset({"data_researcher", "financial_analyst", "industry_analyst", "valuation_analyst",
                   "quantitative_analyst", "reviewer", "risk"})
REVIEW = frozenset({"reviewer", "risk"})
CORE = RESIDENT_TOOL_NAMES
LOCAL = CORE | {"review.check", "execute_code"}
# Exact read-only operations reviewed for the S3 registry. Connector discovery alone grants nothing.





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


def _load_definition(row, role_file):
    require(isinstance(row, dict) and row.get("id") in ROLES,
            "contract_violation", "无效的静态角色标识")
    ref = row.get("instructions_ref")
    require(ref == f"{row['id']}.md" and "instructions" not in row,
            "contract_violation", "角色须引用自己的提示词模板")
    path = role_file.parent / ref
    require(path.resolve().parent == role_file.parent.resolve() and not path.is_symlink(),
            "contract_violation", "角色提示词模板路径无效")
    prompt = path.read_text(encoding="utf-8").strip()
    return Definition.model_validate({**row, "instructions": prompt})


def catalog(*, remote_tools, skill_catalog, role_file=None):
    role_file = role_file or ROLE_FILE
    remote_tools = frozenset(remote_tools)
    try:
        definitions = [_load_definition(row, role_file) for row in json.loads(role_file.read_text(encoding="utf-8"))]
    except (OSError, ValidationError, ValueError, TypeError) as exc:
        raise DomainError("capability_unavailable", "静态角色目录未通过发布校验") from exc
    roles = {r.id: r for r in definitions}
    require(len(definitions) == len(ROLES) and roles.keys() == ROLES, "contract_violation", "七个静态角色须各发布一次")
    for role in roles.values():
        seen = set(role.tools)
        require(role.instructions.strip() and len(seen) == len(role.tools) and seen <= LOCAL | remote_tools,
                "contract_violation", "角色工具白名单无效")
        require(CORE <= seen and (role.id == "reviewer") == ("review.check" in seen)
                and not (role.id in REVIEW and seen.intersection(remote_tools)),
                "contract_violation", "角色职责与工具白名单冲突")
        for skill in role.skills:
            require(skill in skill_catalog and role.id in skill_catalog[skill][1],
                    "contract_violation", "角色方法白名单与 Skill 注册配置不一致")
    return roles


def active(role_id, fingerprint=None, *, remote_tools, skill_catalog, role_file=None):
    role = catalog(remote_tools=remote_tools, skill_catalog=skill_catalog, role_file=role_file).get(role_id)
    require(role is not None, "not_found", "预定义角色不存在")
    require(role.enabled and (fingerprint is None or fingerprint == role.fingerprint),
            "capability_unavailable", "角色已撤销或发布版本已变化")
    return role




def card(role):
    return {"role_id": role.id, "name": role.name, "description": role.description,
            "version": role.version, "fingerprint": role.fingerprint, "enabled": role.enabled}

