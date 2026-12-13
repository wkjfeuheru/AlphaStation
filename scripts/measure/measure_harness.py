"""Entry point: python scripts/measure/measure_harness.py prepare|run|report --help."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'src'))

from benchmarks.harness.cli import main

if __name__ == '__main__':
    raise SystemExit(main())
