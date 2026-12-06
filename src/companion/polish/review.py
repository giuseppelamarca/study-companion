"""Simple spaced repetition (Leitner boxes) for the daily cards.

Each card sits in a box. A higher box means a longer wait before the next review.
  knew   -> one box up
  shaky  -> stays in its box, back tomorrow
  forgot -> back to box 0, back tomorrow
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from .. import db

MARKS = ("knew", "shaky", "forgot")
# Days until the next review, by box.
INTERVALS = (1, 2, 4, 8, 16, 32)
MAX_BOX = len(INTERVALS) - 1


def next_review(box: int, mark: str, today: date) -> tuple[int, date]:
    """Return the card's new box and next review date after `mark`."""
    if mark not in MARKS:
        raise ValueError(f"mark must be one of {MARKS}, got {mark!r}")
    if mark == "knew":
        new_box = min(box + 1, MAX_BOX)
        return new_box, today + timedelta(days=INTERVALS[new_box])
    if mark == "shaky":
        return box, today + timedelta(days=1)
    return 0, today + timedelta(days=1)


def mark_word(conn: sqlite3.Connection, word: str, mark: str, today: date) -> date:
    """Record a review result. Returns the next review date."""
    row = db.get_word(conn, word)
    if row is None:
        raise LookupError(f"'{word}' is not in the word list")
    new_box, due = next_review(row["box"], mark, today)
    conn.execute(
        "UPDATE words SET box = ?, due_on = ?, last_mark = ? WHERE id = ?",
        (new_box, due.isoformat(), mark, row["id"]),
    )
    conn.commit()
    return due


def due_words(conn: sqlite3.Connection, today: date) -> list[sqlite3.Row]:
    """Cards whose review date has arrived, oldest first. Today's new cards are excluded."""
    return conn.execute(
        "SELECT * FROM words WHERE source = 'daily' AND due_on IS NOT NULL "
        "AND due_on <= ? AND added_on < ? ORDER BY due_on, id",
        (today.isoformat(), today.isoformat()),
    ).fetchall()
