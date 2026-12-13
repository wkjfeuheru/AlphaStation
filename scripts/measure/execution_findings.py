"""Offline triage signals. A red flag is not evidence of a root cause."""


def findings(score, row, limits):
    codes = set(score["failures"]) | {code for code, _ in score["issues"]}
    failed = score["verdict"] == "fail"
    flags = {
        "R01": failed,
        "R02": any(c.startswith("E03") for c in codes),
        "R03": any(c.startswith("E04") for c in codes),
        "R04": "E05-01" in codes,
        "R05": "E06-01" in codes,
        "R06": bool(codes & {"E06-01", "E06-02"}),
        "R07": bool(codes & {"E05-02", "E05-03"}),
        "R08": row["triggered"] and failed,
        "R09": "E08-01" in codes,
        "R10": row["tokens"] >= limits[2]
        or row["error"] == "TOKEN_LIMIT"
        or row.get("budget_dimension") == "tokens"
        or ("budget_dimension" not in row and row["error"] == "quota_exceeded"),
        "R11": row["elapsed_ms"] >= 1000 * limits[3]
        or row["error"] == "TASK_TIMEOUT"
        or row.get("budget_dimension") == "execution_ms",
        "R12": "E05-04" in codes,
        "R13": any(c.startswith("E12") for c in codes),
        "R14": not row["cleaned"]
        or any(c.startswith("E13") for c in codes)
        or row.get("judge") == "uncertain",
    }
    rules = [k for k, v in flags.items() if v]
    if not rules and score["verdict"] == "pass" and not codes:
        return None
    return dict(
        rules=rules,
        priority="P0" if flags["R13"] or flags["R14"] else "P1" if failed else "P2",
        first_flag=next((ident for _, ident in score["issues"]), None),
        error=row["error"],
        status="Open",
        cause=None,
        regression_case=score["id"],
        fixed_in=None,
    )
