"""Canonical keys are scoped to the authorized workspace, never the author."""

import re
import unicodedata

STANDARD = {
    "response.language": ("回答语言", "language"),
    "response.detail_level": ("回答长度", "回答详细程度", "response.length", "answer_length", "verbosity"),
    "response.format": ("回答格式", "输出格式", "format"),
    "research.currency": ("货币", "默认货币"),
    "research.unit": ("金额单位", "金额展示单位"),
    "research.period": ("报告期", "研究期间"),
    "research.valuation_method": ("估值方法",),
    "research.data_source": ("数据来源",),
    "report.structure": ("报告结构",),
    "report.style": ("报告风格",),
}
ALIASES = {alias: key for key, aliases in STANDARD.items() for alias in aliases}


def canonical(key):
    name = unicodedata.normalize("NFKC", key).strip().lower()
    name = ALIASES.get(name, name)
    if name.split(".")[0] in {"system", "permissions", "permission", "budget", "security", "tools"}:
        raise ValueError("Reserved preference key")
    if not re.fullmatch(r"[a-z][a-z0-9_]*(?:[.][a-z][a-z0-9_]*)+", name) or len(name) > 96:
        raise ValueError("Invalid preference key")
    return name


def preference_identity(key, text):
    """Collapse equivalent short forms only, preserving any extra qualifiers."""
    normalized = unicodedata.normalize("NFKC", text).strip().casefold().strip(" 。，.!！")
    if key == "response.detail_level":
        if re.fullmatch(
            r"(?:默认|以后默认)?(?:用)?(?:简短|简洁|精简|简明)(?:地)?(?:回答|回复|说明)?", normalized
        ):
            return "concise"
        if normalized in {"回复不要太长", "回答不要太长", "简短一点"}:
            return "concise"
        if re.fullmatch(r"(?:默认|以后默认)?(?:详细|详尽)(?:地)?(?:回答|回复|说明)?", normalized):
            return "detailed"
    return normalized
