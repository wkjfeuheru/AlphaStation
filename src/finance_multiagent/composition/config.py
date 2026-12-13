"""Process configuration passed explicitly to pure agent profiles."""
import json
from os import getenv
from ..agents.profiles import main_profile
from ..harness.capabilities.budget.policy import validate_child_limits


def configured_main_profile():
    limits = validate_child_limits(json.loads(getenv("FMA_SUBAGENT_BUDGET_LIMITS", "{}")))
    return main_profile(child_budget=limits)
