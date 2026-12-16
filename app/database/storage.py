"""Local settings, extraction templates and opt-in activity metadata."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


class Storage:
    def __init__(self, path: Path):
        self.path = path
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS templates (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS activity (
                    id INTEGER PRIMARY KEY, time TEXT, operation TEXT, status TEXT, count INTEGER
                );
            """)
            db.execute("UPDATE activity SET status='interrupted' WHERE status='running'")

    def connect(self):
        return sqlite3.connect(self.path)

    def get(self, key: str, default=None):
        with closing(self.connect()) as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value) -> None:
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))

    def templates(self) -> dict:
        with closing(self.connect()) as db:
            rows = db.execute("SELECT key, value FROM templates ORDER BY key").fetchall()
        return {key: json.loads(value) for key, value in rows}

    def save_template(self, name: str, fields: list[dict]) -> None:
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO templates VALUES (?, ?)", (name, json.dumps(fields, ensure_ascii=False)))

    def start(self, operation: str, count: int) -> int | None:
        if not self.get("history", False):
            return None
        with closing(self.connect()) as db, db:
            return db.execute("INSERT INTO activity (time, operation, status, count) VALUES (?, ?, ?, ?)",
                              (datetime.now(timezone.utc).isoformat(), operation, "running", count)).lastrowid

    def finish(self, task: int | None, status: str) -> None:
        if task is not None:
            with closing(self.connect()) as db, db:
                db.execute("UPDATE activity SET status=? WHERE id=?", (status, task))

    def history(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT time, operation, status, count FROM activity ORDER BY id DESC LIMIT 250").fetchall()

    def clear_history(self) -> None:
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("DELETE FROM activity")
