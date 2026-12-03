from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from .catalog import PRODUCTS


class KeyConflict(Exception):
    """An existing key belongs to a different request."""


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS leads (
                    id INTEGER PRIMARY KEY,
                    request_key TEXT NOT NULL UNIQUE,
                    product_id TEXT NOT NULL,
                    product_name TEXT NOT NULL,
                    name TEXT NOT NULL,
                    contact TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'new'
                        CHECK (status IN ('new','in_progress','closed')),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS notifications (
                    lead_id INTEGER PRIMARY KEY REFERENCES leads(id),
                    available_at REAL NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    lease_token TEXT
                );
                CREATE INDEX IF NOT EXISTS ready_notifications
                    ON notifications(available_at, lead_id);
                CREATE INDEX IF NOT EXISTS leads_by_status ON leads(status, id);
            """)

    @contextmanager
    def connection(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db

    def create_lead(self, key: str, product_id: str, name: str, contact: str):
        with self.connection(write=True) as db:
            existing = db.execute("SELECT * FROM leads WHERE request_key=?", (key,)).fetchone()
            if existing:
                if (existing["product_id"], existing["name"], existing["contact"]) != (product_id, name, contact):
                    raise KeyConflict
                return dict(existing), False
            cursor = db.execute(
                "INSERT INTO leads(request_key, product_id, product_name, name, contact) VALUES(?,?,?,?,?)",
                (key, product_id, PRODUCTS[product_id]["name"], name, contact),
            )
            lead_id = cursor.lastrowid
            db.execute("INSERT INTO notifications(lead_id) VALUES(?)", (lead_id,))
            return dict(db.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()), True

    def get_lead(self, lead_id: int):
        with self.connection() as db:
            row = db.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
            return dict(row) if row else None

    def list_new(self, limit=10, before_id=None):
        with self.connection() as db:
            rows = db.execute(
                """SELECT * FROM leads WHERE status='new' AND (? IS NULL OR id < ?)
                   ORDER BY id DESC LIMIT ?""",
                (before_id, before_id, limit),
            )
            return [dict(row) for row in rows]

    def transition(self, lead_id: int, expected: str, target: str):
        if (expected, target) not in {("new", "in_progress"), ("in_progress", "closed")}:
            raise ValueError("Unknown status transition")
        with self.connection(write=True) as db:
            db.execute("UPDATE leads SET status=? WHERE id=? AND status=?", (target, lead_id, expected))
            row = db.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
            return dict(row) if row else None

    def claim_notification(self):
        now = time.time()
        with self.connection(write=True) as db:
            row = db.execute(
                """SELECT leads.*, n.attempts FROM notifications AS n
                   JOIN leads ON leads.id = n.lead_id WHERE n.available_at <= ?
                   ORDER BY n.available_at, n.lead_id LIMIT 1""",
                (now,),
            ).fetchone()
            if not row:
                return None
            token = uuid4().hex
            # An interrupted delivery becomes available again after the lease expires.
            db.execute(
                "UPDATE notifications SET available_at=?, lease_token=?, attempts=attempts+1 WHERE lead_id=?",
                (now + 120, token, row["id"]),
            )
            return dict(row) | {"lease_token": token, "attempts": row["attempts"] + 1}

    def finish_notification(self, lead_id: int, lease_token: str):
        with self.connection(write=True) as db:
            db.execute("DELETE FROM notifications WHERE lead_id=? AND lease_token=?", (lead_id, lease_token))

    def retry_notification(self, lead_id: int, lease_token: str, delay_seconds: float):
        with self.connection(write=True) as db:
            db.execute(
                "UPDATE notifications SET lease_token=NULL, available_at=? WHERE lead_id=? AND lease_token=?",
                (time.time() + delay_seconds, lead_id, lease_token),
            )
