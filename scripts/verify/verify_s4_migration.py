"""Verify the additive S4 schema against an isolated copy at revision 0010."""

import json

from stage_migration import rehearse


def verify(scalar, before, checkpoint):
    assert scalar("SELECT count(*) FROM sandbox_executions") == 0
    return {}


def main():
    report = rehearse(
        "0010_subagents",
        "0011_sandbox_execution",
        trigger="CREATE TABLE sandbox_executions",
        tables=("sandbox_executions",),
        verify=verify,
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
