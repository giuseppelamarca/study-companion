"""SQLite records for study sessions: what the side panel lists and shows."""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def create_session(conn: sqlite3.Connection, title: str, url: str, source_chars: int) -> str:
    session_id = uuid.uuid4().hex
    now = _now()
    conn.execute(
        "INSERT INTO study_sessions (id, title, url, source_chars, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, 'working', ?, ?)",
        (session_id, title, url, source_chars, now, now),
    )
    conn.commit()
    return session_id


def get_session(conn: sqlite3.Connection, session_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM study_sessions WHERE id = ?", (session_id,)).fetchone()


def list_sessions(conn: sqlite3.Connection, limit: int = 50) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM study_sessions ORDER BY updated_at DESC, rowid DESC LIMIT ?", (limit,)
    ).fetchall()


def update_session(conn: sqlite3.Connection, session_id: str, **fields: Any) -> None:
    fields["updated_at"] = _now()
    assignments = ", ".join(f"{name} = ?" for name in fields)
    conn.execute(
        f"UPDATE study_sessions SET {assignments} WHERE id = ?", (*fields.values(), session_id)
    )
    conn.commit()


def delete_session(conn: sqlite3.Connection, session_id: str) -> bool:
    cur = conn.execute("DELETE FROM study_sessions WHERE id = ?", (session_id,))
    conn.commit()
    return cur.rowcount == 1


def add_message(
    conn: sqlite3.Connection,
    session_id: str,
    role: str,
    kind: str,
    content: str,
    model: str | None = None,
    effort: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO study_messages (session_id, role, kind, content, created_at, model, effort) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (session_id, role, kind, content, _now(), model, effort),
    )
    conn.commit()


def messages(conn: sqlite3.Connection, session_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM study_messages WHERE session_id = ? ORDER BY id", (session_id,)
    ).fetchall()


def fail_interrupted(conn: sqlite3.Connection) -> int:
    """At startup: turns that were running when the service stopped can never finish."""
    cur = conn.execute(
        "UPDATE study_sessions SET status = 'error', "
        "error = 'The service restarted while this was being written. Ask again.', "
        "updated_at = ? WHERE status = 'working'",
        (_now(),),
    )
    conn.commit()
    return cur.rowcount
