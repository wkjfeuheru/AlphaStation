"""One campaign ledger including pilot, retries, embedding and judging.
Integer nano-CNY accounting. Each row represents one physical request.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
import sqlite3
from uuid import uuid4
from pathlib import Path
from ..harness.dataset import digest, encoded
from ..harness.ledger import BudgetStop

SCALE = 10**9
BEIJING = timezone(timedelta(hours=8))
DEEPSEEK = frozenset({"deepseek-flash", "deepseek-v4-pro"})


def beijing_now():
    return datetime.now(BEIJING)


def offpeak_until(instant):
    """Exclusive end of the current window. Conservatively treat weekday holidays as weekdays."""
    if not isinstance(instant, datetime) or instant.utcoffset() is None:
        return None
    t = instant.astimezone(BEIJING)
    if t.weekday() < 5:
        if 9 <= t.hour < 12 or 14 <= t.hour < 18:
            return None
        if 12 <= t.hour < 14:
            return t.replace(hour=14, minute=0, second=0, microsecond=0)
    morning = t.replace(hour=9, minute=0, second=0, microsecond=0)
    if t >= morning:
        morning += timedelta(days=1)
    while morning.weekday() >= 5:
        morning += timedelta(days=1)
    return morning


def units(cny):
    return int((Decimal(str(cny)) * SCALE).to_integral_value(rounding=ROUND_CEILING))


class Ledger:
    # Optional stricter campaign ceiling for a bounded pilot follow-up, in nano-CNY.
    pilot_ceiling: int | None = None

    def __init__(self, campaign, spec):
        root = Path(campaign)
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "campaign.sqlite"
        self.spec = spec.model_copy(deep=True)
        with self.transaction(initialize=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS identity(id INTEGER PRIMARY KEY, token TEXT NOT NULL)"
            )
            db.execute("INSERT OR IGNORE INTO identity VALUES(1,?)", (uuid4().hex,))
            self.identity = db.execute(
                "SELECT token FROM identity WHERE id=1"
            ).fetchone()[0]
            db.execute(
                "CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY, spec TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS calls(id TEXT PRIMARY KEY, phase TEXT, model TEXT, request TEXT, held INTEGER, state TEXT, cost INTEGER, usage TEXT, receipt TEXT)"
            )
            signature = digest(self.spec.model_dump())
            db.execute("INSERT OR IGNORE INTO settings VALUES(1,?)", (signature,))
            if db.execute("SELECT spec FROM settings").fetchone()[0] != signature:
                raise BudgetStop("campaign config changed")

    @contextmanager
    def transaction(self, *, initialize=False):
        # A deleted journal must not silently become a fresh, empty SQLite database.
        if not initialize and not self.path.is_file():
            raise BudgetStop("ledger missing; reconcile before resuming")
        uri = self.path.resolve().as_uri() + ("?mode=rwc" if initialize else "?mode=rw")
        db = sqlite3.connect(uri, uri=True, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                if not initialize:
                    token = db.execute(
                        "SELECT token FROM identity WHERE id=1"
                    ).fetchone()
                    if not token or token[0] != self.identity:
                        raise BudgetStop("ledger replaced")
                yield db
        finally:
            db.close()

    def quote(self, model, inputs, outputs):
        if model not in self.spec.rates or any(
            type(n) is not int or n < 0 for n in (inputs, outputs)
        ):
            raise BudgetStop("unpriced model or invalid token bounds")
        if model == "qwen3.7-plus" and inputs > 256000:
            raise BudgetStop("outside verified price tier")
        if model == "text-embedding-v4" and outputs:
            raise BudgetStop("invalid embedding usage")
        a, b = map(lambda p: Decimal(str(p)), self.spec.rates[model])
        return units((a * inputs + b * outputs) / 1000000)

    def carry_unknown_pilot(self, incident_id, upper_cny):
        """Charge a previously authorized, bounded loss against both caps, never as paid usage."""
        hold = units(upper_cny)
        if not incident_id or hold <= 0:
            raise ValueError("incident and ceiling required")
        key = "prior-lost:" + incident_id
        with self.transaction() as db:
            prior = db.execute("SELECT held FROM calls WHERE id=?", (key,)).fetchone()
            if prior:
                if prior[0] != hold:
                    raise BudgetStop("changed loss estimate")
                return
            totals = self.totals(db)
            if totals["pilot"] + hold > units(self.spec.caps.pilot) or totals[
                "spent"
            ] + totals["held"] + hold > units(self.spec.caps.total):
                raise BudgetStop("carryover exceeds available budget")
            db.execute(
                "INSERT INTO calls VALUES(?, 'pilot','deepseek-flash',?,?,'bounded_loss',NULL,NULL,NULL)",
                (key, incident_id, hold),
            )

    @staticmethod
    def totals(db):
        return dict(
            db.execute("""SELECT
         coalesce(sum(cost),0) spent,
         coalesce(sum(case when cost is null then held else 0 end),0) held,
         coalesce(sum(case when state='bounded_loss' then held else 0 end),0) bounded_loss,
         coalesce(sum(case when phase='pilot' then coalesce(cost,held) else 0 end),0) pilot,
         count(case when state in ('unknown','overrun') then 1 end) blocking
         FROM calls""").fetchone()
        )

    def summary(self):
        with self.transaction() as db:
            return {
                k: v if k == "blocking" else v / SCALE
                for k, v in self.totals(db).items()
            }

    def reserve(self, phase, call_id, model, request_hash, inputs, max_output):
        if (
            phase not in {"pilot", "prepare", "annotate", "calibrate", "run"}
            or not call_id
            or not request_hash
        ):
            raise ValueError("invalid reservation key")
        if inputs <= 0 or (max_output <= 0 and model != "text-embedding-v4"):
            raise BudgetStop("missing upper bound")
        hold = self.quote(model, inputs, max_output)
        with self.transaction() as db:
            row = db.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone()
            if row:
                if (row["phase"], row["model"], row["request"], row["state"]) == (
                    phase,
                    model,
                    request_hash,
                    "settled",
                ):
                    return row["receipt"]
                raise BudgetStop("conflicting or unresolved call, do not resend")
            totals = self.totals(db)
            if totals["blocking"] or totals["spent"] + totals["held"] + hold > units(
                self.spec.caps.total
            ):
                raise BudgetStop("campaign limit or unresolved bill")
            if phase == "pilot" and totals["pilot"] + hold > units(
                self.spec.caps.pilot
            ):
                raise BudgetStop("pilot limit")
            if (
                phase == "pilot"
                and self.pilot_ceiling is not None
                and totals["pilot"] + hold > self.pilot_ceiling
            ):
                raise BudgetStop("pilot follow-up limit")
            db.execute(
                "INSERT INTO calls VALUES(?,?,?,?,?,'reserved',NULL,NULL,NULL)",
                (call_id, phase, model, request_hash, hold),
            )
        return None

    def reserve_for_send(self, phase, call_id, model, request_hash, inputs, max_output):
        """Reserve at peak first. Replays never depend on the current time."""
        receipt = self.reserve(phase, call_id, model, request_hash, inputs, max_output)
        if receipt is not None or phase == "pilot" or model not in DEEPSEEK:
            return receipt, None
        started = beijing_now()
        if offpeak_until(started) is None:
            # Only this newly reserved request, before handing it to a transport.
            with self.transaction() as db:
                released = db.execute(
                    "DELETE FROM calls WHERE id=? AND state='reserved' AND request=? AND phase=? AND model=?",
                    (call_id, request_hash, phase, model),
                )
                if released.rowcount != 1:
                    raise BudgetStop("unsent reservation changed")
            raise BudgetStop(
                "DeepSeek outside verified off-peak hours; no request sent"
            )
        return None, started

    def unknown(self, call_id):
        with self.transaction() as db:
            if not db.execute(
                "UPDATE calls SET state='unknown' WHERE id=? AND state='reserved'",
                (call_id,),
            ).rowcount:
                raise BudgetStop("no open call")

    def settle(self, call_id, inputs, outputs, receipt, *, billed=None, started=None):
        if not receipt:
            raise ValueError("receipt required")
        with self.transaction() as db:
            row = db.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone()
            if not row or row["state"] not in ("reserved", "unknown"):
                raise BudgetStop("no unsettled reservation")
            cost = self.quote(row["model"], inputs, outputs)
            usage = dict(input=inputs, output=outputs)
            if row["phase"] != "pilot" and row["model"] in DEEPSEEK:
                finished = beijing_now()
                end = offpeak_until(started)
                valid_finish = (
                    isinstance(finished, datetime) and finished.utcoffset() is not None
                )
                discount = (
                    row["state"] == "reserved"
                    and end is not None
                    and valid_finish
                    and started <= finished < end
                    and cost <= row["held"]
                )
                usage.update(
                    started_at=started.isoformat()
                    if isinstance(started, datetime)
                    else None,
                    settled_at=finished.isoformat() if valid_finish else None,
                    pricing="offpeak" if discount else "peak",
                    peak_nano_cny=cost,
                )
                if discount:
                    cost = (cost + 1) // 2
            if billed is not None:
                if not Decimal(str(billed)).is_finite() or Decimal(str(billed)) < 0:
                    raise ValueError("invalid bill")
                cost = units(billed)
                usage["pricing"] = "billed"
            state = "settled" if cost <= row["held"] else "overrun"
            db.execute(
                "UPDATE calls SET state=?,cost=?,usage=?,receipt=? WHERE id=?",
                (
                    state,
                    cost,
                    encoded(usage).decode(),
                    receipt,
                    call_id,
                ),
            )
        if state == "overrun":
            raise BudgetStop("bill exceeded reservation; campaign stopped")
