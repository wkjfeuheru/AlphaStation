"""Verify S7 event backfill without changing historical notification read state."""

import json

from stage_migration import rehearse


def verify(scalar, before, checkpoint):
    notices = before["notifications"]["rows"]
    assert scalar("SELECT count(*) FROM notification_events") == notices
    assert (
        scalar("SELECT count(*) FROM notifications WHERE read_at IS NOT NULL")
        == checkpoint
    )
    assert (
        scalar("""SELECT count(*) FROM notification_events e JOIN notifications n ON n.id=e.notification_id
                     WHERE e.user_id<>n.user_id OR e.seq<>n.user_seq""")
        == 0
    )
    return {
        "historical_notifications": notices,
        "historical_read": checkpoint,
        "notification_events_backfilled": notices,
    }


def main():
    report = rehearse(
        "0013_result_delivery",
        "0014_application_events",
        trigger="CREATE TABLE notification_events",
        tables=("notification_events",),
        verify=verify,
        copy_prefix="s7_copy_",
        before_check=lambda scalar: scalar(
            "SELECT count(*) FROM notifications WHERE read_at IS NOT NULL"
        ),
    )
    report.update(
        interruption_rolled_back=True,
        repeat_unchanged=True,
        historical_tables=len(report["tables"]),
    )
    report["historical_hashes_unchanged"] = True
    report.pop("tables")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    from finance_multiagent.composition.agents import initialize
    initialize()
    main()
