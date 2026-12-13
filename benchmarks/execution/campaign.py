"""Opt-in P1 only. The credential is read from stdin, never stored in the experiment."""

import json
import os
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from benchmarks.harness.providers import OfficialDeepSeekModel
from benchmarks.harness.runtime import initialize_database, require_isolated_environment
from finance_multiagent.harness.ports.models import StructuredOutputError

from .budget import CALIBRATED, PROFILE
from .dataset import write
from .delivery import VERSION as DELIVERY_VERSION
from .delivery import contracts
from .pilot import Files, claim, pilot_instructions, schedule
from .runner import run_isolated
from .sources import SNAPSHOT_VERSION, UNITS, definitions, fixture


def checksum(obj):
    return sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def run_once(root, task, factory, model, run=run_isolated):
    key = task["id"]
    claim(root, key)
    started = monotonic()
    record = dict(
        id=key,
        synthetic=True,
        baseline_eligible=False,
        business=[],
        decisions=[],
        sandbox=[],
        usage=[],
        requests=0,
        tokens=None,
        answer="",
        feedback=[],
        faults=[],
        file_events=[],
        files={},
        answers=[],
    )
    try:
        with TemporaryDirectory(prefix="exec-p1-") as folder:
            run(factory, task, model, files=Files(folder), record=record)
    except Exception as error:
        causes = []
        while error is not None and len(causes) < 6:
            causes.append(
                dict(
                    type=type(error).__name__,
                    code=str(getattr(error, "code", ""))[:72],
                    status=getattr(error, "status_code", None),
                    **(
                        error.diagnostics()
                        if isinstance(error, StructuredOutputError)
                        else {}
                    ),
                )
            )
            error = error.__cause__
        record.update(failure=causes[-1]["type"], diagnostics=causes)
    record["wall_ms"] = round(1000 * (monotonic() - started))
    write(root / f"{key}.json", record)
    return record


def execute(root, credential):
    require_isolated_environment()
    if not credential or os.getenv("FMA_BENCH_INTEGRATION") != "1":
        raise ValueError("missing isolated environment or credential")
    factory = initialize_database()
    selected = schedule()
    from finance_multiagent.application import runtime
    from finance_multiagent.application.sources import discovery
    from finance_multiagent.harness import factory as harness_factory
    from finance_multiagent.harness.tools import catalog

    manifest = dict(
        non_baseline=True,
        source="independent synthetic",
        **PROFILE,
        budget_estimator=CALIBRATED,
        temperature=0,
        p2=False,
        snapshot_version=SNAPSHOT_VERSION,
        units_hash=checksum(UNITS),
        delivery_version=DELIVERY_VERSION,
        schema_hash=checksum(contracts(selected)),
        snapshot_hash=checksum(fixture()),
        catalog_hash=checksum(definitions()),
        tasks_hash=checksum(selected),
        prompt_hash=checksum([pilot_instructions(t) for t in selected]),
        runtime_modules={
            module.__name__: sha256(Path(module.__file__).read_bytes()).hexdigest()
            for module in (runtime, discovery, harness_factory, catalog)
        },
        modules={
            p.name: sha256(p.read_bytes()).hexdigest()
            for p in Path(__file__).parent.glob("*.py")
        },
        schedule=[t["id"] for t in selected],
    )
    root.mkdir(parents=True, exist_ok=True)
    target = root / "experiment.json"
    if target.exists():
        if json.loads(target.read_text("utf8")) != manifest:
            raise ValueError("frozen configuration changed")
    else:
        write(target, manifest)
        write(root / "schedule.json", selected)
        write(root / "units.json", UNITS)
        write(root / "delivery.json", contracts(selected))
    for task in selected:
        if (root / (task["id"] + ".started")).exists():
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
        result = run_once(root, task, factory, model)
        print(
            task["id"],
            result.get("failure", "delivered"),
            result["requests"],
            result["tokens"],
            result["wall_ms"],
            flush=True,
        )
        if result.get("failure") and not result["usage"]:
            print("Pause for environment diagnosis", result["diagnostics"], flush=True)
            return 2
    return 0


if __name__ == "__main__":
    if sys.argv[1:] != ["--run-independent-p1"]:
        raise SystemExit("explicit --run-independent-p1 required")
    raise SystemExit(execute(Path("/results/p1"), sys.stdin.readline().strip()))
