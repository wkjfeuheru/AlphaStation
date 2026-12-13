"""Verify the additive S3 schema against an isolated copy at revision 0009."""

import json

from stage_migration import rehearse


def verify(scalar, before, checkpoint):
    assert scalar("SELECT count(*) FROM subagent_dispatches") == 0
    assert scalar("SELECT count(*) FROM subagent_instances") == 0
    return {}


def main():
    report = rehearse(
        "0009_dynamic_planning",
        "0010_subagents",
        trigger="CREATE TABLE subagent_dispatches",
        tables=("subagent_dispatches", "subagent_instances"),
        verify=verify,
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
