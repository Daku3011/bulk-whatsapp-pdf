import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from config import DATABASE_PATH


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class StateManager:
    def __init__(self, path: Path = DATABASE_PATH):
        self.path = path
        self._lock = threading.RLock()
        self._initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._lock, self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS campaigns (
                    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, status TEXT NOT NULL,
                    settings TEXT NOT NULL, message_template TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS contacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, campaign_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
                    timestamp TEXT, error TEXT NOT NULL DEFAULT '', rendered_message TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(campaign_id) REFERENCES campaigns(id)
                );
                CREATE INDEX IF NOT EXISTS contacts_campaign_status ON contacts(campaign_id, status, sequence);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, campaign_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL,
                    FOREIGN KEY(campaign_id) REFERENCES campaigns(id)
                );
                """
            )
            # A contact interrupted in Sending has an unknowable delivery outcome.
            # Mark it Failed for manual review so Resume can never send it twice.
            db.execute(
                "UPDATE contacts SET status='Failed', timestamp=?, error=? WHERE status='Sending'",
                (utc_now(), "Interrupted while sending; verify delivery manually. Not automatically retried."),
            )
            db.execute("UPDATE campaigns SET status='Interrupted' WHERE status='Running'")

    def create_campaign(
        self, campaign_id: str, settings: dict[str, Any], template: str, contacts: list[dict[str, Any]]
    ) -> None:
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO campaigns(id, created_at, status, settings, message_template) VALUES(?,?,?,?,?)",
                (campaign_id, utc_now(), "Pending", json.dumps(settings, ensure_ascii=False), template),
            )
            db.executemany(
                "INSERT INTO contacts(campaign_id, sequence, payload, status) VALUES(?,?,?,'Pending')",
                [
                    (campaign_id, index, json.dumps(contact, ensure_ascii=False))
                    for index, contact in enumerate(contacts, 1)
                ],
            )

    def get_campaign(self, campaign_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
            if not row:
                return None
            result = dict(row)
            result["settings"] = json.loads(result["settings"])
            return result

    def list_campaigns(self) -> list[dict[str, Any]]:
        with self._connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM campaigns ORDER BY created_at DESC")]

    def set_campaign_status(self, campaign_id: str, status: str) -> None:
        with self._lock, self._connect() as db:
            db.execute("UPDATE campaigns SET status=? WHERE id=?", (status, campaign_id))

    def next_pending(self, campaign_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT * FROM contacts WHERE campaign_id=? AND status='Pending' ORDER BY sequence LIMIT 1",
                (campaign_id,),
            ).fetchone()
            if not row:
                return None
            changed = db.execute(
                "UPDATE contacts SET status='Sending' WHERE id=? AND status='Pending'", (row["id"],)
            ).rowcount
            if not changed:
                return None
            result = dict(row)
            result["payload"] = json.loads(result["payload"])
            return result

    def contact_result(
        self, contact_id: int, status: str, error: str = "", rendered_message: str = ""
    ) -> None:
        with self._lock, self._connect() as db:
            db.execute(
                "UPDATE contacts SET status=?, timestamp=?, error=?, rendered_message=? WHERE id=?",
                (status, utc_now(), error, rendered_message, contact_id),
            )

    def event(self, campaign_id: str, message: str, level: str = "info") -> None:
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO events(campaign_id,timestamp,level,message) VALUES(?,?,?,?)",
                (campaign_id, utc_now(), level, message),
            )

    def events(self, campaign_id: str, after_id: int = 0) -> list[dict[str, Any]]:
        with self._connect() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM events WHERE campaign_id=? AND id>? ORDER BY id", (campaign_id, after_id)
                )
            ]

    def contacts(self, campaign_id: str) -> list[dict[str, Any]]:
        with self._connect() as db:
            result = []
            for row in db.execute(
                "SELECT * FROM contacts WHERE campaign_id=? ORDER BY sequence", (campaign_id,)
            ):
                item = dict(row)
                item["payload"] = json.loads(item["payload"])
                result.append(item)
            return result

    def summary(self, campaign_id: str) -> dict[str, Any]:
        with self._connect() as db:
            counts = {row["status"]: row["count"] for row in db.execute(
                "SELECT status, COUNT(*) AS count FROM contacts WHERE campaign_id=? GROUP BY status",
                (campaign_id,),
            )}
            total = sum(counts.values())
            completed = sum(count for key, count in counts.items() if key != "Pending" and key != "Sending")
            return {
                "counts": counts,
                "total": total,
                "completed": completed,
                "progress": round(completed * 100 / total, 1) if total else 0,
            }

    def daily_sent_count(self) -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        with self._connect() as db:
            return db.execute(
                "SELECT COUNT(*) FROM contacts WHERE status='Sent' AND timestamp LIKE ?", (today + "%",)
            ).fetchone()[0]


state = StateManager()
