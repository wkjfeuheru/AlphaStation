"""Run from the project checkout. Model calls require an explicit paid stage."""

from pathlib import Path
import sys

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root), str(root / "src")]
    from benchmarks.memory.cli import main

    raise SystemExit(main())
