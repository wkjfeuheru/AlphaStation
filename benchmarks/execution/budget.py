"""Offline calibration of execution-pilot reservations. Never sizes the context window."""

import argparse
import json
from pathlib import Path

DEFAULT = "backend_bound_v1"
CALIBRATED = "deepseek_flash_high_bytes_div3_v1"
PADDING = 256
PROFILE = dict(
    model="deepseek-flash",
    thinking="enabled",
    reasoning_effort="high",
    max_output_tokens=4096,
)


def estimator_for(model):
    from benchmarks.harness.providers import OfficialDeepSeekModel

    if (
        isinstance(model, OfficialDeepSeekModel)
        and model.base_url.rstrip("/") == "https://api.deepseek.com"
        and all(getattr(model, k) == v for k, v in PROFILE.items())
    ):
        return CALIBRATED
    return DEFAULT


def estimate_input(bound, estimator):
    # OfficialDeepSeekModel.request_size already includes the protocol padding.
    if estimator == CALIBRATED and bound >= PADDING:
        return (bound - PADDING + 2) // 3 + PADDING
    return bound


def summarize(usage):
    rows = [r for r in usage if "estimated_input_tokens" in r]
    actual = sum(r["input_tokens"] for r in rows)
    predicted = sum(r["estimated_input_tokens"] for r in rows)
    errors = [r["estimated_input_tokens"] - r["input_tokens"] for r in rows]
    return dict(
        samples=len(rows),
        actual_input=actual,
        estimated_input=predicted,
        ratio=predicted / actual if actual else None,
        mean_absolute_error=sum(map(abs, errors)) / len(rows) if rows else None,
        underestimates=sum(e < 0 for e in errors),
        max_underestimate=max([0] + [-e for e in errors]),
        reserved=sum(
            r["estimated_input_tokens"] + r["reserved_output_tokens"] for r in rows
        ),
        original_reserved=sum(
            r["window_input_bound"] + r["reserved_output_tokens"] for r in rows
        ),
    )


def replay(config, entries, runs):
    """Recover legacy input bounds only from known fixed-output, settled reservations."""
    if (
        any(config.get(k) != v for k, v in PROFILE.items())
        or config.get("budget_estimator", DEFAULT) != DEFAULT
        or len(entries) != len(runs)
        or {e["case_id"] for e in entries} != set(runs)
    ):
        raise ValueError("expected a matching legacy DeepSeek Flash high ledger")
    output = config["max_output_tokens"]
    rows = []
    for entry in entries:
        key = entry["case_id"]
        run = runs[key]
        usage = run["usage"]
        if (
            run["id"] != key
            or entry["pending"]
            or len(entry["requests"]) != len(usage)
            or run.get("requests", len(usage)) != len(usage)
            or run.get("tokens", entry["tokens"]) != entry["tokens"]
            or sum(u["input_tokens"] + u["output_tokens"] for u in usage)
            != entry["tokens"]
        ):
            raise ValueError(f"{key}: incomplete ledger")
        for index, (q, u) in enumerate(zip(entry["requests"], usage, strict=True), 1):
            bound = q["reserved"] - output
            if (
                q["status"] != "settled"
                or q["settled"] != u["input_tokens"] + u["output_tokens"]
                or bound < PADDING
                or not 0 <= u["output_tokens"] <= output
                or u["input_tokens"] < 0
            ):
                raise ValueError(f"{key}: request {index} inconsistent")
            estimate = estimate_input(bound, CALIBRATED)
            rows.append(
                dict(
                    case_id=key,
                    request=index,
                    window_input_bound=bound,
                    reserved_output_tokens=output,
                    input_tokens=u["input_tokens"],
                    output_tokens=u["output_tokens"],
                    estimated_input_tokens=estimate,
                    input_error=estimate - u["input_tokens"],
                )
            )
    return dict(
        offline=True,
        model_requests_added=0,
        estimator=CALIBRATED,
        assumption="legacy reserved = UTF-8 bytes + 256 + 4096; settled attempts only",
        summary=summarize(rows),
        requests=rows,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    def read(name):
        return json.loads((args.directory / name).read_text("utf8"))

    cfg = read("experiment.json")
    from .pilot import PILOT

    if tuple(cfg["schedule"]) != PILOT or not cfg["non_baseline"] or cfg["p2"]:
        raise ValueError("expected independent pilot")
    result = replay(
        cfg, read("budget-audit.json"), {k: read(k + ".json") for k in PILOT}
    )
    with args.out.open("x", encoding="utf8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
