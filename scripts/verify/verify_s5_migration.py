"""Verify the additive S5 schema against an isolated copy at revision 0011."""

import json

from stage_migration import rehearse


def verify(scalar, before, checkpoint):
    assert scalar("SELECT count(*) FROM research_context_snapshots") == 0
    return {}


def main():
    report = rehearse(
        "0011_sandbox_execution",
        "0012_research_knowledge",
        trigger="CREATE TABLE research_context_snapshots",
        tables=("research_context_snapshots",),
        verify=verify,
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
