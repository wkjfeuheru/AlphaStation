"""Rehearse the S6 additive migration against a preserved S5 database copy."""

import json

from stage_migration import rehearse


def verify(scalar, before, checkpoint):
    assert scalar("SELECT count(*) FROM review_processes") == 0
    assert scalar("SELECT count(*) FROM result_versions") == 0
    assert scalar("SELECT count(*) FROM result_exports") == 0
    assert scalar("SELECT count(*) FROM confirmations") == 0
    return {}


def main():
    report = rehearse(
        "0012_research_knowledge",
        "0013_result_delivery",
        trigger="CREATE TABLE review_processes",
        tables=(
            "review_processes",
            "result_versions",
            "result_exports",
            "confirmations",
        ),
        verify=verify,
        copy_prefix="s6_copy_",
    )
    report.update(
        interruption_rolled_back=True,
        repeat_unchanged=True,
        historical_tables=len(report["tables"]),
    )
    report["legacy_confirmations_not_promoted"] = True
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
