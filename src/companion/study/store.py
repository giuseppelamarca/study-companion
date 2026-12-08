"""SQLite records for study sessions: what the side panel lists and shows, and the marks
the reader makes on the page."""

from __future__ import annotations

import json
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


COPY_KINDS = ("print", "pdf")


def set_copy(conn: sqlite3.Connection, session_id: str, kind: str, size: int) -> None:
    """Record that the session has a saved copy (the file is kept by the caller)."""
    if kind not in COPY_KINDS:
        raise ValueError(f"kind must be one of {COPY_KINDS}")
    now = _now()
    conn.execute(
        "UPDATE study_sessions SET copy_kind = ?, copy_bytes = ?, copy_at = ?, updated_at = ? "
        "WHERE id = ?",
        (kind, size, now, now, session_id),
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


def session_urls(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every session's address, newest first: how the extension knows a page is studied."""
    return conn.execute(
        "SELECT id, url FROM study_sessions ORDER BY updated_at DESC, rowid DESC"
    ).fetchall()


# --- marks -------------------------------------------------------------------

MARK_KINDS = ("text", "ink")
MARK_COLORS = ("yellow", "green", "blue", "pink")  # highlighter colours, for text marks
INK_COLORS = ("red", "blue", "green", "black")  # pen colours, for ink strokes
COLORS_BY_KIND = {"text": MARK_COLORS, "ink": INK_COLORS}
MAX_MARKS = 3000  # per session; every pen stroke is one


def _check_color(kind: str, color: str) -> None:
    allowed = COLORS_BY_KIND[kind]
    if color not in allowed:
        raise ValueError(f"A {kind} mark's colour must be one of {', '.join(allowed)}.")


def _touch(conn: sqlite3.Connection, session_id: str, now: str) -> None:
    conn.execute("UPDATE study_sessions SET updated_at = ? WHERE id = ?", (now, session_id))


def add_mark(
    conn: sqlite3.Connection,
    session_id: str,
    kind: str,
    quote: str,
    anchor: dict[str, Any],
    color: str,
    note: str = "",
) -> int:
    if kind not in MARK_KINDS:
        raise ValueError(f"kind must be one of {MARK_KINDS}")
    _check_color(kind, color)
    now = _now()
    cur = conn.execute(
        "INSERT INTO study_marks (session_id, kind, quote, anchor, color, note, created_at, "
        "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, kind, quote, json.dumps(anchor, ensure_ascii=False), color, note, now, now),
    )
    _touch(conn, session_id, now)
    conn.commit()
    return int(cur.lastrowid)


def marks(conn: sqlite3.Connection, session_id: str) -> list[sqlite3.Row]:
    """A session's marks in the order they were made."""
    return conn.execute(
        "SELECT * FROM study_marks WHERE session_id = ? ORDER BY id", (session_id,)
    ).fetchall()


def count_marks(conn: sqlite3.Connection, session_id: str) -> int:
    row = conn.execute("SELECT COUNT(*) FROM study_marks WHERE session_id = ?", (session_id,))
    return int(row.fetchone()[0])


def get_mark(conn: sqlite3.Connection, session_id: str, mark_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM study_marks WHERE session_id = ? AND id = ?", (session_id, mark_id)
    ).fetchone()


def update_mark(
    conn: sqlite3.Connection,
    session_id: str,
    mark_id: int,
    *,
    note: str | None = None,
    color: str | None = None,
) -> bool:
    """Change a mark's note and/or colour. False if the session has no such mark."""
    row = get_mark(conn, session_id, mark_id)
    if row is None:
        return False
    fields: dict[str, Any] = {}
    if note is not None:
        fields["note"] = note
    if color is not None:
        _check_color(row["kind"], color)
        fields["color"] = color
    if fields:
        now = fields["updated_at"] = _now()
        assignments = ", ".join(f"{name} = ?" for name in fields)
        conn.execute(
            f"UPDATE study_marks SET {assignments} WHERE session_id = ? AND id = ?",
            (*fields.values(), session_id, mark_id),
        )
        _touch(conn, session_id, now)
        conn.commit()
    return True


def delete_mark(conn: sqlite3.Connection, session_id: str, mark_id: int) -> bool:
    cur = conn.execute(
        "DELETE FROM study_marks WHERE session_id = ? AND id = ?", (session_id, mark_id)
    )
    if cur.rowcount:
        _touch(conn, session_id, _now())
    conn.commit()
    return cur.rowcount == 1


def set_mark_heading(
    conn: sqlite3.Connection,
    session_id: str,
    mark_id: int,
    heading: dict[str, Any],
    commit: bool = True,
) -> bool:
    """Fill in the heading above an older text mark, found later on the open page. A heading
    the mark already has is never replaced. Not an edit by the reader, so no time changes."""
    row = get_mark(conn, session_id, mark_id)
    if row is None or row["kind"] != "text":
        return False
    try:
        anchor = json.loads(row["anchor"] or "{}")
    except ValueError:
        anchor = {}
    if not isinstance(anchor, dict):
        anchor = {}
    if isinstance(anchor.get("heading"), dict):
        return False
    anchor["heading"] = heading
    conn.execute(
        "UPDATE study_marks SET anchor = ? WHERE session_id = ? AND id = ?",
        (json.dumps(anchor, ensure_ascii=False), session_id, mark_id),
    )
    if commit:
        conn.commit()
    return True


# --- the mind map made from the marks ----------------------------------------

MAP_STATUSES = ("building", "ready")


def get_map(conn: sqlite3.Connection, session_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM study_maps WHERE session_id = ?", (session_id,)).fetchone()


def save_map(
    conn: sqlite3.Connection,
    session_id: str,
    data: dict[str, Any],
    status: str,
    error: str | None = None,
) -> None:
    if status not in MAP_STATUSES:
        raise ValueError(f"status must be one of {MAP_STATUSES}")
    now = _now()
    conn.execute(
        "INSERT INTO study_maps (session_id, data, status, error, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (session_id) DO UPDATE SET "
        "data = excluded.data, status = excluded.status, error = excluded.error, "
        "updated_at = excluded.updated_at",
        (session_id, json.dumps(data, ensure_ascii=False), status, error, now, now),
    )
    conn.commit()


MAP_RESTARTED = "The service restarted while keywords were being written. Press Update map."


def fail_interrupted(conn: sqlite3.Connection) -> int:
    """At startup: turns that were running when the service stopped can never finish. A map
    whose keywords were being written is usable as it is, with first words where they are
    missing."""
    now = _now()
    cur = conn.execute(
        "UPDATE study_sessions SET status = 'error', "
        "error = 'The service restarted while this was being written. Ask again.', "
        "updated_at = ? WHERE status = 'working'",
        (now,),
    )
    conn.execute(
        "UPDATE study_maps SET status = 'ready', error = ?, updated_at = ? "
        "WHERE status = 'building'",
        (MAP_RESTARTED, now),
    )
    conn.commit()
    return cur.rowcount
