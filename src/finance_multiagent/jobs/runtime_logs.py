"""Daily UTC files for application stdout/stderr managed by the scheduler."""
from datetime import date, datetime, timedelta, timezone
import io
from pathlib import Path
import re
import runpy
import sys
from threading import RLock

DIRECTORY = Path("/var/log/research")
MODULES = {"api":"uvicorn", "scheduler":"finance_multiagent.jobs.scheduler", "worker":"finance_multiagent.jobs.worker"}


def expire(folder, today, days):
    if not folder.is_dir():
        return
    for path in folder.iterdir():
        match = re.fullmatch(r"(?:api|scheduler|worker)-(\d{4}-\d{2}-\d{2})\.log", path.name)
        if match and date.fromisoformat(match[1]) < today - timedelta(days=days) and not path.is_symlink():
            path.unlink(missing_ok=True)


class DailyLog(io.TextIOBase):
    def __init__(self, name):
        self.name_prefix = name
        self.day = None
        self.stream = None
        self.lock = RLock()

    def write(self, message):
        day = datetime.now(timezone.utc).date()
        with self.lock:
            if day != self.day:
                target = DIRECTORY/f"{self.name_prefix}-{day}.log"
                stream = target.open("a", encoding="utf-8", buffering=1)
                if self.stream:
                    self.stream.close()
                self.day, self.stream = day, stream
            return self.stream.write(message)

    def flush(self):
        with self.lock:
            if self.stream:
                self.stream.flush()


if __name__ == "__main__":
    name = sys.argv.pop(1)
    module = MODULES[name]
    sys.stdout = sys.stderr = DailyLog(name)
    runpy.run_module(module, run_name="__main__", alter_sys=True)
