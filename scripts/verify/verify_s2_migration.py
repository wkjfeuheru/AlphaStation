"""Verify 0009 against a restored 0008 database inside the isolated Compose project."""

import json

from stage_migration import rehearse


def verify(scalar, before, checkpoint):
    assert scalar("SELECT count(*) FROM route_decisions") == 0
    assert scalar("SELECT count(*) FROM plan_changes") == 0
    assert not scalar(
        "SELECT count(*) FROM plans WHERE runtime_version=1 AND execution_mode IS NOT NULL"
    )
    assert not scalar(
        "SELECT count(*) FROM plans WHERE runtime_version=2 AND source='direct' AND execution_mode IS DISTINCT FROM 'direct'"
    )
    return {}


def main():
    report = rehearse(
        "0008_execution_scope",
        "0009_dynamic_planning",
        trigger="CREATE TABLE route_decisions",
        tables=("route_decisions", "plan_changes"),
        verify=verify,
    )
    report.update(before=report["from"], after=report["to"])
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
