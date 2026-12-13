"""Temporary application catalog binding; pure role validation lives in Agents."""
from finance_multiagent.agents import roles as definitions
from finance_multiagent.agents.roles import ROLE_FILE
from finance_multiagent.agents.roles import ROLES
from finance_multiagent.agents.roles import REVIEW
from finance_multiagent.agents.roles import CORE
from finance_multiagent.agents.roles import LOCAL
from finance_multiagent.agents.roles import Definition
from finance_multiagent.agents.roles import card
from finance_multiagent.agents.skill_catalog import CATALOG
from finance_multiagent.application.sources.iwencai import TOOLS
from finance_multiagent.harness.capabilities.permission.scope import Grant
from finance_multiagent.harness.capabilities.permission.scope import narrow

REMOTE = frozenset(f"iwencai::{tool}" for tool in TOOLS)


def catalog():
    return definitions.catalog(remote_tools=REMOTE, skill_catalog=CATALOG, role_file=ROLE_FILE)


def active(role_id, fingerprint=None):
    return definitions.active(role_id, fingerprint, remote_tools=REMOTE, skill_catalog=CATALOG, role_file=ROLE_FILE)
