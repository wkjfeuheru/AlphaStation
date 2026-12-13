"""Translate old client preferences and historical records at the application boundary."""
from finance_multiagent.agents.profiles import AgentProfile
from finance_multiagent.application.runtime import main_profile

LEGACY_MODES = frozenset({"direct", "planning", "ptc", "hybrid"})


def from_legacy(mode):
    profile = main_profile()
    if mode is None:
        return profile
    if mode not in LEGACY_MODES:
        raise ValueError("unknown legacy execution preference")
    return profile.model_copy(update={"planning": "off" if mode == "direct" else "global",
        "delegate": mode in {"planning", "hybrid"}, "ptc": mode in {"ptc", "hybrid"},
        "child_ptc": mode == "hybrid"})


def profile_for_plan(plan):
    saved = (plan.root_spec or {}).get("harness_profile")
    profile = AgentProfile.model_validate(saved) if saved else from_legacy(getattr(plan, "execution_mode", None))
    if (plan.orchestration or {}).get("constraints", {}).get("no_code"):
        profile = profile.model_copy(update={"ptc": False, "child_ptc": False})
    return profile
