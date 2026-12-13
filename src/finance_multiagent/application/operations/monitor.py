"""Emit operational readings and transition alerts on the existing worker heartbeat."""

import json
import os
import shutil
from sqlalchemy import text

from finance_multiagent.application.sources.iwencai import RETIRED_SOURCES


def snapshot(s):
    row = (
        s.execute(
            text("""SELECT
      (SELECT count(*) FROM turns WHERE status='running') AS running_turns,
      (SELECT count(*) FROM turns WHERE status='queued') AS queued_turns,
      (SELECT coalesce(avg((status='failed')::int),0) FROM task_runs
       WHERE ended_at>now()-interval '15 minutes') AS task_failure_rate,
      (SELECT coalesce(percentile_cont(0.95) within group
        (order by extract(epoch from (ended_at-started_at))*1000),0) FROM task_runs
       WHERE ended_at>now()-interval '15 minutes' AND started_at IS NOT NULL) AS task_duration_p95_ms,
      (SELECT count(*) FROM connectors WHERE enabled
       AND NOT (name = ANY(:retired_sources))
       AND status IN ('down','error','unavailable','offline')) AS unavailable_sources,
      (SELECT coalesce(avg((status='error')::int),0) FROM provenance_records WHERE fetched_at>now()-interval '15 minutes') AS tool_error_rate,
      (SELECT coalesce(sum(cost_cny),0) FROM cost_ledger WHERE created_at>=current_date) AS daily_cost_cny,
      (SELECT coalesce(sum(prompt_tokens+completion_tokens),0) FROM cost_ledger WHERE created_at>=current_date) AS daily_tokens
    """),
            {"retired_sources": sorted(RETIRED_SOURCES)},
        )
        .mappings()
        .one()
    )
    data = {k: float(v) for k, v in row.items()}
    disk = shutil.disk_usage("/workspaces")
    data["disk_used_pct"] = round(100 * disk.used / disk.total, 2)
    return data


def report(s, previous):
    metrics = snapshot(s)
    checks = {
        "task_failure_rate": float(os.getenv("FMA_ALERT_FAILURE_RATE", ".1")),
        "queued_turns": float(os.getenv("FMA_ALERT_QUEUE", "7")),
        "unavailable_sources": 1,
        "tool_error_rate": float(os.getenv("FMA_ALERT_FAILURE_RATE", ".1")),
        "disk_used_pct": float(os.getenv("FMA_ALERT_DISK_PCT", "90")),
    }
    active = {k for k, limit in checks.items() if metrics[k] >= limit}
    print(json.dumps({"event": "ops.metrics", **metrics}), flush=True)
    for k in sorted(active ^ previous):
        print(
            json.dumps(
                {
                    "event": "ops.alert",
                    "metric": k,
                    "state": "firing" if k in active else "resolved",
                    "value": metrics[k],
                    "threshold": checks[k],
                }
            ),
            flush=True,
        )
    return active
