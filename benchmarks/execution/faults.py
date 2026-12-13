"""One controller per task, shared by concurrent SDK calls."""

from threading import Lock

FAULTS = {
    "J01": "timeout",
    "J02": "timeout",
    "J03": "range_limit",
    "J04": "batch_limit",
    "J05": "empty",
    "J06": "missing_field",
    "J07": "unavailable",
    "J08": "partial",
    "J09": "type_error",
    "J10": "after_receipts",
}


class Controller:
    def __init__(self, fault=None):
        if fault and fault not in FAULTS:
            raise ValueError(fault)
        self.fault = fault
        self.events = []
        self.lock = Lock()
        self.missing = {"600519", "000858"}

    def inject(self, tool, symbols, years, logical, metrics=()):
        with self.lock:
            f = self.fault
            if not f:
                return
            target = (
                "select_astock"
                if f == "J07"
                else "sandbox"
                if f in ("J09", "J10")
                else "query_finance_data"
            )
            if tool != target:
                return
            if f in ("J01", "J02") and (2025 not in years or "600519" not in symbols):
                return
            if f == "J02" and self.events and logical != self.events[0]["logical"]:
                return
            if f == "J03" and len(years) <= 3 or f == "J04" and len(symbols) <= 3:
                return
            if (
                f == "J05"
                and "adjusted" not in metrics
                or f == "J06"
                and "cashflow" not in metrics
            ):
                return
            if f == "J08":
                lost = self.missing.intersection(symbols)
                if not lost:
                    return
                self.missing -= lost
                result = sorted(lost)
            else:
                if self.events and f in ("J01", "J05", "J06", "J09", "J10"):
                    return
                result = FAULTS[f]
            self.events.append(dict(fault=f, logical=logical, tool=tool, effect=result))
            return result
