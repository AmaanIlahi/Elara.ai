"""SQLite storage. This is the only module that builds a database path.

One ClinicStore is one open connection to one clinic's file. Whoever holds a
store can reach that clinic's data and no other.
"""

import sqlite3
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from app.clinics import clock
from app.clinics.config import CLINIC_ID_PATTERN
from app.core.config import settings

CLINIC_SCHEMA = """
CREATE TABLE IF NOT EXISTS patients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    dob TEXT NOT NULL,
    phone TEXT,
    visited INTEGER NOT NULL DEFAULT 0 CHECK (visited IN (0, 1)),
    last_visit_note TEXT,
    code_hash TEXT,
    code_failures INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    is_seed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    doctor_id TEXT NOT NULL,
    start_at TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'booked' CHECK (status IN ('booked', 'cancelled', 'done')),
    is_seed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    line_id TEXT NOT NULL,
    action TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    batch_id TEXT,
    review_reason TEXT,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY,
    line_id TEXT,
    visitor_id TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('booking', 'callback')),
    reason_code TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    callback_phone TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'declined')),
    decided_at TEXT,
    is_seed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_booking_per_slot
    ON appointments(doctor_id, start_at) WHERE status = 'booked';
CREATE UNIQUE INDEX IF NOT EXISTS one_upcoming_per_doctor
    ON appointments(patient_id, doctor_id) WHERE status = 'booked';
"""

PLATFORM_SCHEMA = """
CREATE TABLE IF NOT EXISTS lines (
    id TEXT PRIMARY KEY,
    clinic_id TEXT NOT NULL,
    status TEXT NOT NULL,
    vapi_call_id TEXT,
    visitor_id TEXT NOT NULL,
    verified_patient_id INTEGER,
    failed_lookups INTEGER NOT NULL DEFAULT 0,
    client_key TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    outcome TEXT,
    caller_first_name TEXT,
    caller_last_name TEXT,
    caller_phone TEXT
);
CREATE TABLE IF NOT EXISTS faults (
    visitor_id TEXT NOT NULL,
    clinic_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (visitor_id, clinic_id, kind)
);
CREATE TABLE IF NOT EXISTS call_metrics (
    line_id TEXT PRIMARY KEY,
    turn_latency_p50_ms REAL,
    turn_latency_p95_ms REAL,
    turn_latency_average_ms REAL,
    turns INTEGER,
    seconds REAL,
    cost REAL,
    model_latency_p50_ms REAL,
    model_latency_p95_ms REAL,
    voice_latency_p50_ms REAL,
    voice_latency_p95_ms REAL,
    transcriber_latency_p50_ms REAL,
    transcriber_latency_p95_ms REAL,
    endpointing_latency_p50_ms REAL,
    endpointing_latency_p95_ms REAL,
    user_interruptions INTEGER,
    assistant_interruptions INTEGER
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    line_id TEXT NOT NULL,
    clinic_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    tool TEXT,
    status TEXT,
    summary TEXT,
    ms INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_line ON events(line_id, id);
"""


class Database:
    """One SQLite connection in autocommit mode with explicit transactions."""

    def __init__(self, path: Path, schema: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        # 2 s: the calendar read timeout in ARCHITECTURE_V2.md section 14.
        self.conn = sqlite3.connect(path, timeout=2, isolation_level=None)
        try:
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(schema)
        except Exception:
            self.conn.close()
            raise

    def execute(self, sql: str, params=()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    def one(self, sql: str, params=()) -> Optional[sqlite3.Row]:
        rows = self.conn.execute(sql, params).fetchall()
        return rows[0] if rows else None

    def all(self, sql: str, params=()) -> list:
        return self.conn.execute(sql, params).fetchall()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Write transaction. Nested use joins the outer one."""
        if self.conn.in_transaction:
            yield
            return
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def normalize_name(value: str) -> str:
    """Trim, case-fold and strip accents. Compared exactly: no fuzzy matching."""
    decomposed = unicodedata.normalize("NFKD", value or "")
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(plain.casefold().replace("\u2019", "'").split())


class ClinicStore(Database):
    def __init__(self, clinic_id: str):
        if not CLINIC_ID_PATTERN.fullmatch(clinic_id or ""):
            raise ValueError("invalid clinic id")
        self.clinic_id = clinic_id
        super().__init__(Path(settings.data_dir) / "clinics" / f"{clinic_id}.db", CLINIC_SCHEMA)

    def find_patient(self, first_name: str, last_name: str, dob: str) -> Optional[sqlite3.Row]:
        wanted = (normalize_name(first_name), normalize_name(last_name))
        for row in self.all("SELECT * FROM patients WHERE dob = ? ORDER BY is_seed DESC, id", (dob,)):
            if (normalize_name(row["first_name"]), normalize_name(row["last_name"])) == wanted:
                return row
        return None

    def add_patient(self, first_name: str, last_name: str, dob: str, phone: Optional[str]) -> int:
        cursor = self.execute(
            "INSERT INTO patients (first_name, last_name, dob, phone, created_at) VALUES (?, ?, ?, ?, ?)",
            (first_name.strip(), last_name.strip(), dob, phone, clock.stamp(clock.utcnow())),
        )
        return cursor.lastrowid

    def delete_old_visitor_data(self, cutoff: str) -> None:
        """Remove visitor rows (is_seed = 0) created before `cutoff`."""
        with self.transaction():
            self.execute("DELETE FROM appointments WHERE is_seed = 0 AND created_at < ?", (cutoff,))
            self.execute("DELETE FROM reviews WHERE is_seed = 0 AND created_at < ?", (cutoff,))
            self.execute("DELETE FROM drafts WHERE expires_at < ?", (cutoff,))
            self.execute(
                "DELETE FROM patients WHERE is_seed = 0 AND created_at < ? "
                "AND NOT EXISTS (SELECT 1 FROM appointments a WHERE a.patient_id = patients.id)",
                (cutoff,),
            )


# Columns added after platform.db first shipped. CREATE TABLE IF NOT EXISTS leaves
# an old table as it is, so they are added here. Existing rows read as null.
_ADDED_COLUMNS = {
    "call_metrics": {
        **{
            f"{part}_latency_{p}_ms": "REAL"
            for part in ("model", "voice", "transcriber", "endpointing")
            for p in ("p50", "p95")
        },
        "user_interruptions": "INTEGER",
        "assistant_interruptions": "INTEGER",
    },
    "lines": {"caller_first_name": "TEXT", "caller_last_name": "TEXT", "caller_phone": "TEXT"},
}


class PlatformStore(Database):
    """platform.db: lines, faults, metrics and events. No patient data."""

    def __init__(self):
        super().__init__(Path(settings.data_dir) / "platform.db", PLATFORM_SCHEMA)
        if self._missing_columns():
            # Checked again under the write lock: another connection may add them first.
            with self.transaction():
                for table, column, kind in self._missing_columns():
                    self.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")

    def _missing_columns(self) -> list:
        missing = []
        for table, columns in _ADDED_COLUMNS.items():
            present = {row["name"] for row in self.all(f"PRAGMA table_info({table})")}
            missing += [(table, column, kind) for column, kind in columns.items() if column not in present]
        return missing
