"""Run the isolated P0 execution benchmark."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from benchmarks.execution.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
