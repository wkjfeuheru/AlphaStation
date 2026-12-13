"""Offline-first evaluation entrypoint."""

import argparse
import json
import re
from pathlib import Path
from .budget import Ledger
from .dataset import DEFAULT, spec, validate, freeze_dataset
from .providers import Metered
from . import workflow
from ..harness.dataset import write_json


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument(
        "command",
        choices=[
            "prepare",
            "validate",
            "pilot",
            "annotate",
            "review",
            "freeze",
            "calibrate",
            "run",
            "report",
            "compare",
            "budget",
        ],
    )
    p.add_argument("--campaign", required=True, type=Path)
    p.add_argument("--spec", type=Path, default=DEFAULT)
    p.add_argument("--dataset", default="v1", choices=["v1"])
    p.add_argument("--live", action="store_true")
    p.add_argument("--intent-only", action="store_true")
    p.add_argument("--split", choices=["dev", "test"], default="dev")
    p.add_argument("--stage-cap-cny", type=int, default=10)
    p.add_argument("--total-cap-cny", type=int, default=200)
    p.add_argument("--batch-size", type=int, default=20)
    p.add_argument("--experiment", default="v0")
    p.add_argument("--baseline", default="v0")
    p.add_argument(
        "--stage", choices=["labels", "pilot-labels", "hitl"], default="labels"
    )
    p.add_argument("--import", dest="sheet", type=Path)
    args = p.parse_args(argv)
    conf = spec(args.spec)
    root = args.campaign
    source = root / "source"
    if not all(
        re.fullmatch(r"[a-zA-Z0-9_-]+", s) for s in (args.experiment, args.baseline)
    ):
        p.error("invalid experiment id")
    if (args.stage_cap_cny, args.total_cap_cny, args.batch_size) != (
        conf.caps.pilot,
        conf.caps.total,
        conf.batch_size,
    ):
        p.error("execution limits must match locked config")
    dest = root / "experiments" / args.experiment
    cmd = args.command
    if args.live and cmd in ("pilot", "annotate", "run"):
        # One paid campaign, independent of movable benchmark reports.
        expected = (
            Path(__file__).resolve().parents[2]
            / "var"
            / "memory-evaluation"
            / "campaign-v1"
        )
        if root.resolve() != expected.resolve():
            p.error("live runs share var/memory-evaluation/campaign-v1")
        marker = expected.parent / "campaign-v1.identity"
        if not marker.is_file() or not (root / "campaign.sqlite").is_file():
            p.error("billing journal missing; reconcile before any paid call")
        if Ledger(root, conf).identity != marker.read_text(encoding="utf8").strip():
            p.error("billing journal changed")
    if cmd == "pilot" and args.intent_only:
        if not args.live:
            p.error("explicit --live required")
        from .pilot import intent_pilot
        import asyncio

        result = asyncio.run(intent_pilot(root, Ledger(root, conf)))
    elif cmd == "prepare":
        result = workflow.plan(root, conf)
    elif cmd in ("pilot", "annotate"):
        if not args.live:
            p.error("explicit --live is required for blind labeling")
        provider = Metered(Ledger(root, conf), cmd, live=True)
        result = workflow.annotate(root, conf, provider, pilot=cmd == "pilot")
    elif cmd == "review":
        if not args.sheet:
            p.error("--import workbook required")
        result = workflow.review(root, args.sheet, args.stage)
    elif cmd == "calibrate":
        result = workflow.run_calibration(root, conf)
    elif cmd == "run":
        ask = Metered(Ledger(root, conf), cmd, live=True).ask if args.live else None
        result = workflow.evaluate(
            root, args.experiment, conf, split=args.split, ask=ask
        )
    elif cmd == "report":
        result = workflow.read(dest / "summary.json")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    elif cmd == "compare":
        result = workflow.compare_runs(root / "experiments" / args.baseline, dest)
    elif args.command == "budget":
        result = Ledger(root, conf).summary()
    elif args.command == "freeze":
        workflow.check_reviews(root)
        result = freeze_dataset(source, root / "frozen" / args.dataset, conf.seed)
    elif source.exists():
        result = validate(source)
    else:
        result = {"config": conf.version, "dataset": "missing", "paid_calls": 0}
    if cmd in ("pilot", "annotate", "run"):
        write_json(root / "usage/cost_summary.json", Ledger(root, conf).summary())
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0
