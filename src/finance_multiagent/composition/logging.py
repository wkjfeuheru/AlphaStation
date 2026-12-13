"""Launch an application process with the existing daily log sink."""
import runpy
import sys
from finance_multiagent.infrastructure.events.logging import DailyLog

MODULES = {"api":"uvicorn", "scheduler":"finance_multiagent.composition.scheduler", "worker":"finance_multiagent.composition.worker"}

if __name__ == "__main__":
    name = sys.argv.pop(1)
    sys.stdout = sys.stderr = DailyLog(name)
    runpy.run_module(MODULES[name], run_name="__main__", alter_sys=True)
