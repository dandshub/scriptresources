"""SQLite ledger: the record of what has been issued, sent and paid."""
import json
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
    seq          INTEGER PRIMARY KEY,
    number       TEXT NOT NULL UNIQUE,
    client_id    TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end   TEXT NOT NULL,
    content      TEXT NOT NULL,          -- JSON, exactly as issued
    pdf          BLOB NOT NULL,          -- exactly as sent
    message_id   TEXT,                   -- Graph draft, once created
    sent_at      TEXT,
    paid_on      TEXT,
    error        TEXT,                   -- why the last attempt to send failed
    UNIQUE (client_id, period_start)
);
CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


class Busy(Exception):
    pass


class Store:
    def __init__(self, data_dir):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.dir = data_dir
        self.db = sqlite3.connect(data_dir / "invoices.db")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        columns = [r["name"] for r in self.db.execute("PRAGMA table_info(invoices)")]
        if "error" not in columns:  # ledger from before the web page existed
            self.db.execute("ALTER TABLE invoices ADD COLUMN error TEXT")

    def close(self):
        self.db.close()

    @contextmanager
    def lock(self):
        """One run at a time. SQLite drops the lock if the process dies."""
        guard = sqlite3.connect(self.dir / "run.lock", timeout=0, isolation_level=None)
        try:
            try:
                guard.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError:
                raise Busy("another run is in progress") from None
            yield
        finally:
            guard.close()

    def issue(self, client_id, prefix, first_number, start, end, make):
        """Take the next number and save the invoice in one transaction, so a
        failure can neither skip a number nor use one twice."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            last = self.db.execute("SELECT max(seq) FROM invoices").fetchone()[0]
            seq = max(first_number, (last or 0) + 1)
            number = f"{prefix}{seq:04d}"
            content, pdf = make(number)
            self.db.execute(
                "INSERT INTO invoices (seq, number, client_id, period_start, period_end,"
                " content, pdf) VALUES (?,?,?,?,?,?,?)",
                (seq, number, client_id, start.isoformat(), end.isoformat(),
                 json.dumps(content), pdf))
        return number

    def for_client(self, client_id):
        return self.db.execute(
            "SELECT * FROM invoices WHERE client_id = ? ORDER BY seq", (client_id,)).fetchall()

    def all(self):
        return self.db.execute("SELECT * FROM invoices ORDER BY seq").fetchall()

    def get(self, number):
        return self.db.execute("SELECT * FROM invoices WHERE number = ?", (number,)).fetchone()

    def update(self, seq, column, value):
        assert column in ("message_id", "sent_at", "paid_on", "error")
        with self.db:
            self.db.execute(f"UPDATE invoices SET {column} = ? WHERE seq = ?", (value, seq))

    def alerted(self, key):
        return self.db.execute("SELECT 1 FROM alerts WHERE key = ?", (key,)).fetchone()

    def mark_alerted(self, key):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO alerts VALUES (?)", (key,))

    def get_meta(self, key):
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row and row["value"]

    def set_meta(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
