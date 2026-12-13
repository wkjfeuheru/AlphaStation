"""Single-attempt rerun of the four quota failures in the frozen synthetic pilot."""

import json
import os
import sys
from hashlib import sha256
from pathlib import Path

from benchmarks.execution.budget import CALIBRATED, PROFILE, estimator_for
from benchmarks.execution.campaign import checksum, run_once
from benchmarks.execution.dataset import write
from benchmarks.execution.pilot import PILOT, pilot_instructions
from benchmarks.execution.sources import definitions, fixture
from benchmarks.harness.providers import OfficialDeepSeekModel
from benchmarks.harness.runtime import initialize_database, require_isolated_environment

KEYS = ("A01", "C01", "D02", "J01")
SOURCE = "b6d7e2e3cc59a014adc2f574e6ad27a82f93b91a38be52fa2c58ca165531760c"


def frozen(source):
    manifest = json.loads((source / "experiment.json").read_text("utf8"))
    tasks = json.loads((source / "schedule.json").read_text("utf8"))
    checks = dict(
        **PROFILE,
        temperature=0,
        non_baseline=True,
        p2=False,
        snapshot_hash=checksum(fixture()),
        catalog_hash=checksum(definitions()),
        tasks_hash=SOURCE,
        prompt_hash=checksum([pilot_instructions(t) for t in tasks]),
    )
    if (
        checksum(tasks) != SOURCE
        or tuple(t["id"] for t in tasks) != PILOT
        or any(manifest.get(k) != v for k, v in checks.items())
    ):
        raise ValueError("pilot conditions changed")
    return manifest, [t for t in tasks if t["id"] in KEYS]


def execute(root, credential):
    require_isolated_environment()
    if not credential or os.environ.get("FMA_BENCH_INTEGRATION") != "1":
        raise ValueError("isolated benchmark and stdin credential required")
    original, tasks = frozen(root / "source")
    if tuple(t["id"] for t in tasks) != KEYS:
        raise ValueError("wrong task selection")
    manifest = dict(
        parent_hash=checksum(original),
        non_baseline=True,
        p2=False,
        **PROFILE,
        temperature=0,
        budget_estimator=CALIBRATED,
        tasks_hash=checksum(tasks),
        snapshot_hash=original["snapshot_hash"],
        catalog_hash=original["catalog_hash"],
        schedule=list(KEYS),
        prompt_hash=checksum([pilot_instructions(t) for t in tasks]),
        modules={
            p.name: sha256(p.read_bytes()).hexdigest()
            for p in Path("benchmarks/execution").glob("*.py")
        },
    )
    path = root / "experiment.json"
    if path.exists():
        if json.loads(path.read_text("utf8")) != manifest:
            raise ValueError("inconsistent rerun configuration")
    else:
        write(path, manifest)
        write(root / "schedule.json", tasks)
    factory = initialize_database()
    for task in tasks:
        key = task["id"]
        if (root / (key + ".started")).exists():
            if not (root / (key + ".json")).exists():
                raise ValueError("unresolved prior attempt")
            continue
        _, calls, tokens, seconds = task["limits"]
        os.environ["FMA_RESEARCH_BUDGET_CONFIG"] = json.dumps(
            dict(
                tokens=dict(limit=tokens),
                tool_calls=dict(limit=calls),
                execution_ms=dict(limit=seconds * 1000),
                recoveries=dict(limit=3),
                cost_cny=dict(limit=0),
            )
        )
        model = OfficialDeepSeekModel(
            **PROFILE,
            api_key=credential,
            base_url="https://api.deepseek.com",
            timeout=90,
        )
        if estimator_for(model) != CALIBRATED:
            raise ValueError("incorrect budget policy")
        result = run_once(root, task, factory, model)
        print(
            key,
            result.get("failure", "delivered"),
            result["requests"],
            result["tokens"],
            result["wall_ms"],
            flush=True,
        )
        if result.get("failure") and not result["usage"]:
            print(result["diagnostics"], flush=True)
            return 2
    return 0


if __name__ == "__main__":
    if sys.argv[1:] != ["--run-budget-four"]:
        raise SystemExit("explicit --run-budget-four required")
    raise SystemExit(execute(Path("/results"), sys.stdin.readline().strip()))
