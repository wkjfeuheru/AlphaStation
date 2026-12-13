"""Replay scheduling and governance checks in the isolated harness test container."""
import os
from pathlib import Path
import subprocess
import sys


def main():
    if not os.environ.get("POSTGRES_DB", "").endswith("_s1_test") or os.environ.get("FMA_REVIEW_TEST") != "1":
        raise SystemExit("Use the isolated harness test database with FMA_REVIEW_TEST=1")
    subprocess.run([
        sys.executable, "-m", "pytest", "-q",
        "tests/unit/application/test_automation_schedule.py",
        "tests/unit/application/test_scheduled_verification.py",
        "tests/unit/application/test_research_contract.py",
        "tests/integration/application/test_scheduled_tasks.py",
        "tests/integration/application/test_review_fixes.py::test_disabled_automation_owner_cannot_continue_or_publish",
    ], cwd=Path(__file__).resolve().parents[2], check=True)


if __name__ == "__main__":
    main()
