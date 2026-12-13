"""Experiment-only SQLite journal: atomic reservations, no silent reruns or free unknowns."""
from contextlib import contextmanager
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from time import time


class BudgetStop(RuntimeError):
    pass


class ExperimentLedger:
    def __init__(self, path, *, cap, input_price, output_price):
        self.path = str(path)
        self.cap, self.input_price, self.output_price = map(lambda v: None if v is None else Decimal(str(v)), (cap, input_price, output_price))
        self.priced = self.input_price is not None and self.output_price is not None
        if ((input_price is None) != (output_price is None) or (self.cap is not None and not self.priced)
                or any(not v.is_finite() or v <= 0 for v in (self.cap, self.input_price, self.output_price) if v is not None)
                or (self.cap is not None and self.cap > 30)):
            raise ValueError('positive verified prices and a cap no greater than 30 CNY required')
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.execute('CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY, value TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, metadata TEXT NOT NULL, started REAL NOT NULL, result TEXT, tools INTEGER NOT NULL DEFAULT 0)')
            db.execute('CREATE TABLE IF NOT EXISTS calls (id TEXT PRIMARY KEY, run_id TEXT NOT NULL, status TEXT NOT NULL, held TEXT NOT NULL, cost TEXT, input INTEGER, output INTEGER, duration_ms INTEGER, error TEXT)')
            if 'token_bound' not in {r[1] for r in db.execute('PRAGMA table_info(calls)')}:
                db.execute('ALTER TABLE calls ADD COLUMN token_bound INTEGER')
            db.execute('CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, value TEXT NOT NULL)')
            frozen = json.dumps([None if v is None else str(v) for v in (self.cap, self.input_price, self.output_price)])
            row = db.execute('SELECT value FROM config WHERE id=1').fetchone()
            if row and row[0] != frozen:
                raise ValueError('experiment pricing cannot change on resume')
            db.execute('INSERT OR IGNORE INTO config VALUES (1,?)', (frozen,))

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def bind(self, config):
        value = json.dumps(config, sort_keys=True, ensure_ascii=False, allow_nan=False)
        with self.transaction() as db:
            row = db.execute('SELECT value FROM config WHERE id=2').fetchone()
            if row and row[0] != value:
                raise ValueError('experiment configuration changed; use a new output directory')
            db.execute('INSERT OR IGNORE INTO config VALUES (2,?)', (value,))

    def start(self, run_id, metadata):
        with self.transaction() as db:
            return db.execute('INSERT OR IGNORE INTO runs (id,metadata,started) VALUES (?,?,?)',
                              (run_id, json.dumps(metadata), time())).rowcount == 1

    def event(self, run_id, value):
        with self.transaction() as db:
            db.execute('INSERT INTO events(run_id,value) VALUES (?,?)', (run_id, json.dumps(value, ensure_ascii=False, allow_nan=False)))

    def business_call(self, run_id):
        with self.transaction() as db:
            count = db.execute('SELECT tools FROM runs WHERE id=?', (run_id,)).fetchone()
            if not count or count[0] >= 60:
                raise BudgetStop('business tool call limit')
            db.execute('UPDATE runs SET tools=tools+1 WHERE id=?', (run_id,))

    def _spending(self, db):
        rows = db.execute('SELECT status,held,cost FROM calls').fetchall()
        halt = db.execute('SELECT value FROM config WHERE id=3').fetchone()
        return {'spent_cny': sum((Decimal(r['cost']) for r in rows if r['cost'] is not None), Decimal(0)) if self.priced else None,
                'held_cny': sum((Decimal(r['held']) for r in rows if r['status'] in {'reserved', 'unknown'}), Decimal(0)) if self.priced else None,
                'halt_reason': halt[0] if halt else None,
                'unsettled': sum(r['status'] in {'reserved', 'unknown'} for r in rows)}

    def spending(self):
        with self.transaction() as db:
            return self._spending(db)

    def reserve(self, run_id, call_id, input_bound, max_output, *, allow_unknown_retry=False):
        if any(type(v) is not int or v < 0 for v in (input_bound, max_output)):
            raise ValueError('invalid token bounds')
        with self.transaction() as db:
            current = self._spending(db)
            if current['halt_reason']:
                raise BudgetStop(current['halt_reason'])
            blocking = current['unsettled']
            if self.cap is None:
                # No monetary ceiling: an unknown amount in an already failed run
                # does not prevent independent runs. Never retry that run or a live attempt.
                blocking = db.execute("SELECT count(*) FROM calls c LEFT JOIN runs r ON r.id=c.run_id "
                    "WHERE c.status IN ('reserved','unknown') AND "
                    "(c.run_id=? OR c.status='reserved' OR r.result IS NULL)", (run_id,)).fetchone()[0]
                if allow_unknown_retry:
                    # Only the caller's classified transient failure may be retried.
                    # Unknown attempts retain their entire conservative token hold.
                    blocking = db.execute("SELECT count(*) FROM calls c LEFT JOIN runs r ON r.id=c.run_id "
                        "WHERE c.status IN ('reserved','unknown') AND "
                        "(c.status='reserved' OR (c.run_id=? AND c.token_bound IS NULL) "
                        "OR (c.run_id<>? AND r.result IS NULL))", (run_id, run_id)).fetchone()[0]
            if blocking:
                raise BudgetStop('unknown or unsettled model usage; explicit reconciliation required')
            previous = db.execute('SELECT input,output,status,token_bound FROM calls WHERE run_id=?', (run_id,)).fetchall()
            tokens = sum((r['input'] or 0) + (r['output'] or 0) if r['status'] == 'settled'
                         else r['token_bound'] or 120000 for r in previous)
            if len(previous) >= 40 or tokens + input_bound + max_output > 120000:
                raise BudgetStop('model call or token budget limit')
            ceiling = (Decimal(input_bound) * self.input_price + Decimal(max_output) * self.output_price) / 1000000 if self.priced else None
            if self.cap is not None and current['spent_cny'] + current['held_cny'] + ceiling > self.cap:
                raise BudgetStop('experiment cost budget exceeded')
            db.execute('INSERT INTO calls(id,run_id,status,held,token_bound) VALUES (?,?,?,?,?)',
                       (call_id, run_id, 'reserved', str(ceiling) if ceiling is not None else 'unpriced', input_bound + max_output))

    def unknown(self, call_id):
        with self.transaction() as db:
            db.execute("UPDATE calls SET status='unknown' WHERE id=? AND status='reserved'", (call_id,))

    def settle(self, call_id, usage, duration_ms, *, error=None):
        incoming, outgoing = usage.get('input_tokens'), usage.get('output_tokens')
        if any(type(v) is not int or v < 0 for v in (incoming, outgoing)):
            self.unknown(call_id)
            raise BudgetStop('invalid provider usage; held as unknown')
        cost = (Decimal(incoming) * self.input_price + Decimal(outgoing) * self.output_price) / 1000000 if self.priced else None
        with self.transaction() as db:
            row = db.execute('SELECT * FROM calls WHERE id=?', (call_id,)).fetchone()
            if not row or row['status'] == 'settled':
                raise ValueError('missing or already settled model attempt')
            db.execute("UPDATE calls SET status='settled',input=?,output=?,cost=?,duration_ms=?,error=? WHERE id=?",
                       (incoming, outgoing, str(cost) if cost is not None else None, duration_ms, error, call_id))
            overflow = self.priced and cost > Decimal(row['held'])
            if overflow:
                db.execute('INSERT OR REPLACE INTO config VALUES (3,?)', ('provider usage exceeded conservative reservation',))
        if overflow:
            raise BudgetStop('provider usage exceeded conservative reservation; stop experiment')

    def finish(self, run_id, result):
        with self.transaction() as db:
            if db.execute('UPDATE runs SET result=? WHERE id=? AND result IS NULL',
                          (json.dumps(result, ensure_ascii=False, allow_nan=False), run_id)).rowcount != 1:
                raise ValueError('result already finalized or run missing')

    def usage(self, run_id):
        with self.transaction() as db:
            rows = db.execute('SELECT * FROM calls WHERE run_id=?', (run_id,)).fetchall()
            tools = db.execute('SELECT tools FROM runs WHERE id=?', (run_id,)).fetchone()
            requests, = db.execute(
                "SELECT coalesce(sum(json_array_length(value,'$.business_timings')),0) FROM events WHERE run_id=?",
                (run_id,)).fetchone()
        physical = tools[0] if tools else 0
        unknown = any(r['status'] != 'settled' for r in rows)
        known = sum((r['input'] or 0) + (r['output'] or 0) for r in rows)
        return {'tokens': None if unknown else known, 'known_tokens': known, 'model_calls': len(rows),
                'input_tokens': sum(r['input'] or 0 for r in rows), 'output_tokens': sum(r['output'] or 0 for r in rows),
                'usage_unknown': unknown, 'business_calls': physical,
                'logical_business_calls': max(requests, physical),
                'cost_cny': str(sum((Decimal(r['cost']) for r in rows if r['cost'] is not None), Decimal(0))) if self.priced else None}

    def results(self):
        with self.transaction() as db:
            rows = db.execute('SELECT * FROM runs ORDER BY started,id').fetchall()
        return [{**json.loads(row['metadata']), 'run_id': row['id'], **self.usage(row['id']),
                 **(json.loads(row['result']) if row['result'] is not None else
                    {'success': False, 'failure': 'harness_error', 'errors': ['interrupted run; never automatically rerun'], 'elapsed_ms': None})}
                for row in rows]
