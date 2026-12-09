"""Stockage SQLite (Vague A). Migrations numérotées, réversibles (chaque migration fournit un `down`).

Choix : SQLite suffit pour un petit univers et un poste local ; le schéma reste portable
vers PostgreSQL/Timescale si la mesure de charge le justifie (voir docs/AXON_IMPLEMENTATION_PLAN.md).
Les prix/tailles sont stockés en TEXT décimal exact, jamais en REAL.
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from ..domain.events import EventEnvelope, QuarantineRecord, Side, Trade

MIGRATIONS: list[tuple[int, str, str]] = [
    (1, """
    CREATE TABLE instruments (
        instrument_id TEXT PRIMARY KEY, venue_id TEXT NOT NULL, venue_symbol TEXT NOT NULL,
        kind TEXT NOT NULL, base_asset TEXT NOT NULL, quote_asset TEXT NOT NULL, settle_asset TEXT NOT NULL,
        tick_size TEXT NOT NULL, lot_size TEXT NOT NULL, contract_type TEXT NOT NULL,
        contract_multiplier TEXT NOT NULL, status TEXT NOT NULL,
        UNIQUE (venue_id, venue_symbol)
    );
    CREATE TABLE raw_events (
        event_id TEXT PRIMARY KEY, schema_version INTEGER NOT NULL, event_type TEXT NOT NULL,
        source_id TEXT NOT NULL, venue_id TEXT NOT NULL, instrument_id TEXT NOT NULL,
        event_time TEXT NOT NULL, received_at TEXT NOT NULL, available_at TEXT NOT NULL,
        sequence INTEGER, quality TEXT NOT NULL, payload TEXT NOT NULL, provenance TEXT NOT NULL
    );
    CREATE INDEX raw_events_inst_time ON raw_events (instrument_id, event_time);
    CREATE TABLE trades (
        event_id TEXT PRIMARY KEY REFERENCES raw_events(event_id),
        instrument_id TEXT NOT NULL, venue_trade_id TEXT NOT NULL, price TEXT NOT NULL, size TEXT NOT NULL,
        aggressor TEXT NOT NULL, event_time TEXT NOT NULL, event_ts REAL NOT NULL, sequence INTEGER,
        quality TEXT NOT NULL,
        UNIQUE (instrument_id, venue_trade_id)
    );
    CREATE INDEX trades_inst_ts ON trades (instrument_id, event_ts);
    CREATE TABLE coverage (
        instrument_id TEXT NOT NULL, source_id TEXT NOT NULL, start_ts REAL NOT NULL, end_ts REAL NOT NULL,
        first_seq INTEGER, last_seq INTEGER, PRIMARY KEY (instrument_id, source_id, start_ts)
    );
    CREATE TABLE quarantine (
        id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL, reason TEXT NOT NULL,
        raw TEXT NOT NULL, received_at TEXT NOT NULL
    );
    CREATE TABLE official_candles (
        instrument_id TEXT NOT NULL, source_id TEXT NOT NULL, interval_s INTEGER NOT NULL, t INTEGER NOT NULL,
        open TEXT NOT NULL, high TEXT NOT NULL, low TEXT NOT NULL, close TEXT NOT NULL, volume TEXT,
        incomplete INTEGER NOT NULL DEFAULT 0, fetched_at TEXT NOT NULL,
        PRIMARY KEY (instrument_id, source_id, interval_s, t)
    );
    """, """
    DROP TABLE official_candles; DROP TABLE quarantine; DROP TABLE coverage;
    DROP TABLE trades; DROP TABLE raw_events; DROP TABLE instruments;
    """),
]


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.migrate()

    # --- migrations ----------------------------------------------------------------------
    def schema_version(self) -> int:
        self.conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT)")
        row = self.conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        return row[0] or 0

    def migrate(self, target: int | None = None) -> None:
        with self._lock:
            current = self.schema_version()
            target = max(v for v, _, _ in MIGRATIONS) if target is None else target
            if target > current:
                for v, up, _ in MIGRATIONS:
                    if current < v <= target:
                        self.conn.executescript("BEGIN;" + up + f"INSERT INTO schema_migrations VALUES ({v}, '{_now()}');COMMIT;")
            elif target < current:
                for v, _, down in reversed(MIGRATIONS):
                    if target < v <= current:
                        self.conn.executescript("BEGIN;" + down + f"DELETE FROM schema_migrations WHERE version={v};COMMIT;")

    # --- écritures -----------------------------------------------------------------------
    def upsert_instruments(self, instruments) -> None:
        with self._lock:
            self.conn.executemany(
                "INSERT OR REPLACE INTO instruments VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [(i.instrument_id, i.venue_id, i.venue_symbol, i.kind.value, i.base_asset, i.quote_asset,
                  i.settle_asset, str(i.tick_size), str(i.lot_size), i.contract_type.value,
                  str(i.contract_multiplier), i.status.value) for i in instruments])

    def insert_trade(self, env: EventEnvelope, trade: Trade) -> bool:
        """Insère l'événement brut + la transaction normalisée de façon atomique. Renvoie False si doublon."""
        import json
        with self._lock:
            try:
                self.conn.execute("BEGIN")
                self.conn.execute(
                    "INSERT INTO raw_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (env.event_id, env.schema_version, env.event_type, env.source_id, env.venue_id, env.instrument_id,
                     env.event_time.isoformat(), env.received_at.isoformat(), env.available_at.isoformat(),
                     env.sequence, env.quality.value, json.dumps(env.payload), json.dumps(env.provenance)))
                self.conn.execute(
                    "INSERT INTO trades VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (env.event_id, trade.instrument_id, trade.venue_trade_id, str(trade.price), str(trade.size),
                     trade.aggressor.value, trade.event_time.isoformat(), trade.event_time.timestamp(),
                     trade.sequence, env.quality.value))
                self.conn.execute("COMMIT")
                return True
            except sqlite3.IntegrityError:
                self.conn.execute("ROLLBACK")
                return False

    def quarantine(self, rec: QuarantineRecord) -> None:
        with self._lock:
            self.conn.execute("INSERT INTO quarantine (source_id, reason, raw, received_at) VALUES (?,?,?,?)",
                              (rec.source_id, rec.reason, rec.raw, rec.received_at.isoformat()))

    def extend_coverage(self, instrument_id: str, source_id: str, start_ts: float, end_ts: float,
                        first_seq: int | None, last_seq: int | None, contiguous: bool) -> None:
        """Prolonge le dernier segment si la séquence est contiguë, sinon ouvre un nouveau segment."""
        with self._lock:
            last = self.conn.execute(
                "SELECT start_ts, end_ts, last_seq FROM coverage WHERE instrument_id=? AND source_id=? "
                "ORDER BY start_ts DESC LIMIT 1", (instrument_id, source_id)).fetchone()
            if last and contiguous:
                self.conn.execute(
                    "UPDATE coverage SET end_ts=?, last_seq=COALESCE(?, last_seq) "
                    "WHERE instrument_id=? AND source_id=? AND start_ts=?",
                    (max(end_ts, last["end_ts"]), last_seq, instrument_id, source_id, last["start_ts"]))
            else:
                self.conn.execute("INSERT OR REPLACE INTO coverage VALUES (?,?,?,?,?,?)",
                                  (instrument_id, source_id, start_ts, end_ts, first_seq, last_seq))

    def upsert_official_candles(self, instrument_id: str, source_id: str, interval_s: int, rows: list[dict]) -> None:
        with self._lock:
            self.conn.executemany(
                "INSERT OR REPLACE INTO official_candles VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [(instrument_id, source_id, interval_s, r["t"], str(r["open"]), str(r["high"]), str(r["low"]),
                  str(r["close"]), str(r["volume"]) if "volume" in r else None, int(r.get("incomplete", False)),
                  _now()) for r in rows])

    # --- lectures ------------------------------------------------------------------------
    def trades(self, instrument_id: str, start_ts: float, end_ts: float, limit: int = 200_000,
               as_of: datetime | None = None) -> list[Trade]:
        q = ("SELECT t.* FROM trades t JOIN raw_events r ON r.event_id=t.event_id "
             "WHERE t.instrument_id=? AND t.event_ts>=? AND t.event_ts<?")
        args: list = [instrument_id, start_ts, end_ts]
        if as_of is not None:
            q += " AND r.available_at<=?"
            args.append(as_of.isoformat())
        q += " ORDER BY t.event_ts, t.sequence LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self.conn.execute(q, args).fetchall()
        return [Trade(r["instrument_id"], r["venue_trade_id"], Decimal(r["price"]), Decimal(r["size"]),
                      Side(r["aggressor"]), datetime.fromisoformat(r["event_time"]), r["sequence"]) for r in rows]

    def last_trades(self, instrument_id: str, n: int = 50) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT venue_trade_id, price, size, aggressor, event_time, quality FROM trades "
                "WHERE instrument_id=? ORDER BY event_ts DESC, sequence DESC LIMIT ?", (instrument_id, n)).fetchall()
        return [dict(r) for r in rows]

    def coverage(self, instrument_id: str) -> list[tuple[float, float]]:
        with self._lock:
            rows = self.conn.execute("SELECT start_ts, end_ts FROM coverage WHERE instrument_id=? ORDER BY start_ts",
                                     (instrument_id,)).fetchall()
        return [(r[0], r[1]) for r in rows]

    def official_candles(self, instrument_id: str, interval_s: int, start: int, end: int) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM official_candles WHERE instrument_id=? AND interval_s=? AND t>=? AND t<? ORDER BY t",
                (instrument_id, interval_s, start, end)).fetchall()
        return [dict(r) for r in rows]

    def counts(self) -> dict:
        with self._lock:
            return {t: self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                    for t in ("raw_events", "trades", "quarantine", "official_candles")}

    def ping(self) -> bool:
        with self._lock:
            return self.conn.execute("SELECT 1").fetchone()[0] == 1


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
