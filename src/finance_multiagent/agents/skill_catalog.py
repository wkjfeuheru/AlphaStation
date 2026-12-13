"""Shipped skill configuration and resource location; no publication I/O."""
from pathlib import Path

CATALOG = {
    "evidence_research": (
        "证据研究",
        ["data-research", "data_researcher", "leader"],
        ["data.market", "data.financial", "data.disclosure"],
        False,
        "核对标的、报告期和币种。逐条记录来源、获取时间、时点局限和数值单位。",
    ),
    "macro_research": (
        "宏观研究",
        ["industry_analyst", "leader"],
        ["data.macro", "data.disclosure"],
        True,
        "对照指标口径和发布时间，区分领先与滞后指标。将经济变化与标的敞口逐项关联。",
    ),
    "industry_research": (
        "行业研究",
        ["industry_analyst", "leader"],
        ["data.industry", "data.disclosure"],
        True,
        "从供需、产能与价格核对行业变化，列出能从原始资料复核的观察及适用范围。",
    ),
    "company_research": (
        "公司研究",
        ["financial_analyst", "leader"],
        ["data.disclosure", "data.industry"],
        True,
        "核实公司披露、分部构成和行业对照。区分经营事实、管理层表述与推断。",
    ),
    "financial_analysis": (
        "财务分析",
        ["financial-analysis", "financial_analyst", "leader"],
        [],
        True,
        "从绑定的上游输入核对期间、单位及会计口径。列出计算式、分母、异常值和缺失数据。",
    ),
    "financial_modeling": ("金融建模", ["financial-analysis", "valuation_analyst", "quantitative_analyst", "leader"], [], False, "按冻结输入计算并保留模型文件。"),
    "research_review": ("研究审核", ["review", "reviewer", "risk", "leader"], [], False, "分别核验事实、逻辑和模型，定位证据与具体问题。"),
    "report_comment": ("个股点评", ["leader"], [], True, "按模板组织点评，并保留证据标识。"),
}
LEGACY = {"financial_modeling": "金融分析建模技能包", "report_comment": "专业报告生成技能包"}
# Preserve published fingerprints for historical reads while retiring the former role packs.
RETIRED_ROLE_PACKS = frozenset({
    "source_check", "financial_quality", "industry_structure", "valuation_reasoning",
    "quant_reproducibility", "review_checks", "risk_reasoning",
})
METHODS = set(CATALOG) - {"report_comment", "financial_modeling", "research_review"}
PACK_ROOT = Path(__file__).resolve().parent / "skills"

