"""The grammar tab: lessons with a keyword chain, a story and a cartoon, like the word cards.

The lessons themselves are files that ship with the app (content.py reads and checks
them). The database only keeps what belongs to this learner: each lesson's cartoon and its
reviews, in the same Leitner boxes as the words.

A lesson's cartoon is drawn by the same animator as a word's (art.py): the chain here
holds the endings, particles or question words to remember, and the banner shows the
pattern instead of a word.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date
from typing import Any

from ..config import Settings
from . import art, content, review

log = logging.getLogger(__name__)

JOB_NAME = "grammar-art"


def sections() -> list[dict[str, Any]]:
    return content.load_grammar()


def all_lessons() -> list[dict[str, Any]]:
    return [lesson for section in sections() for lesson in section["lessons"]]


def find(lesson_id: str) -> dict[str, Any] | None:
    return next((lesson for lesson in all_lessons() if lesson["id"] == lesson_id), None)


def states(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    return {row["lesson_id"]: row for row in conn.execute("SELECT * FROM grammar_state")}


def lesson_json(
    lesson: dict[str, Any],
    state: sqlite3.Row | None,
    voice_url: str | None = None,
    voice_clips: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A lesson as the page gets it: the content plus this learner's cartoon, reviews and
    the recording of its story (voice_url: None when there is no fresh one; voice_clips:
    where the keywords, the first example and the story are in it, None when not cut)."""
    return lesson | {
        "image_url": f"/media/{state['image_path']}" if state and state["image_path"] else None,
        "image_alt": (state["image_alt"] if state else "") or "",
        "soundtrack": json.loads(state["image_sound"]) if state and state["image_sound"] else None,
        "last_mark": state["last_mark"] if state else None,
        "due_on": state["due_on"] if state else None,
        "voice_url": voice_url,
        "voice_clips": voice_clips if voice_url else None,
    }


def overview(
    conn: sqlite3.Connection, voices: dict[str, tuple[str, dict[str, Any] | None]] | None = None
) -> list[dict[str, Any]]:
    """Every section and lesson; `voices`: {lesson id: (recording URL, clips)}."""
    state = states(conn)
    voices = voices or {}
    return [
        section
        | {
            "lessons": [
                lesson_json(l, state.get(l["id"]), *voices.get(l["id"], (None, None)))
                for l in section["lessons"]
            ]
        }
        for section in sections()
    ]


def mark_lesson(conn: sqlite3.Connection, lesson_id: str, mark: str, today: date) -> date:
    """Record a review of a lesson. Returns the next review date."""
    if find(lesson_id) is None:
        raise LookupError(f"'{lesson_id}' is not a grammar lesson")
    row = conn.execute(
        "SELECT box FROM grammar_state WHERE lesson_id = ?", (lesson_id,)
    ).fetchone()
    new_box, due = review.next_review(row["box"] if row else 0, mark, today)
    conn.execute(
        "INSERT INTO grammar_state (lesson_id, box, due_on, last_mark) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (lesson_id) DO UPDATE SET box = excluded.box, due_on = excluded.due_on, "
        "last_mark = excluded.last_mark",
        (lesson_id, new_box, due.isoformat(), mark),
    )
    conn.commit()
    return due


# ---------- cartoons ----------

def lesson_request(lesson: dict[str, Any]) -> str:
    """The request to the animator for one lesson (the rules are art.ART_SYSTEM_PROMPT)."""
    beats = "\n".join(
        f"  {i}. {link['keyword'].upper()}  (for the Polish \"{link['part']}\": {link['stands_for']})"
        for i, link in enumerate(lesson["chain"], 1)
    )
    return (
        "This cartoon teaches a rule of Polish GRAMMAR instead of a single word. Everything "
        "else works the same way: the chain lists what the learner must remember (endings, "
        "particles, question words) with the keyword that sounds like each, and each keyword's "
        "bubble shows the keyword in capitals with its Polish piece small underneath.\n"
        f"Rule: {lesson['title']}. {lesson['summary']}\n"
        f"Keyword chain ({content.LANGUAGE}), one beat per keyword, in this order:\n"
        f"{beats}\n"
        f"Story to animate: {lesson['story']}\n"
        f"Art direction: {lesson['art_direction']}\n"
        "The punchline must show what the rule is FOR, as the story's ending does.\n"
        f"Text for the final banner, exactly as written, as large as fits in one line (it is "
        f"the pattern of the rule, not a word; where a piece of it belongs to a keyword, "
        f"colour it like that keyword's bubble): {lesson['banner']}\n"
        "In the soundtrack, word_at is the moment the banner lands: a short Polish example "
        "sentence is spoken then, so leave about two seconds of quiet after it."
    )


def draw_lesson(
    conn: sqlite3.Connection, client: Any, settings: Settings, lesson: dict[str, Any], today: date
) -> float:
    """Draw one lesson's cartoon and store it. Returns the cost. Raises art.ArtError."""
    relative = f"grammar/{lesson['id']}.svg"
    alt, soundtrack, cost = art.draw_cartoon(
        conn, client, settings, lesson_request(lesson), relative, today, JOB_NAME
    )
    conn.execute(
        "INSERT INTO grammar_state (lesson_id, image_path, image_alt, image_sound) "
        "VALUES (?, ?, ?, ?) ON CONFLICT (lesson_id) DO UPDATE SET "
        "image_path = excluded.image_path, image_alt = excluded.image_alt, "
        "image_sound = excluded.image_sound",
        (lesson["id"], relative, alt, soundtrack),
    )
    conn.commit()
    return cost


def draw_lessons(
    conn: sqlite3.Connection,
    client: Any,
    settings: Settings,
    today: date,
    section: str | None = None,
    only: list[str] | None = None,
    limit: int | None = None,
    progress: Any = None,
) -> art.ArtResult:
    """Draw the cartoons of lessons that have none, in course order.

    `only` names lessons to draw again even if they have a cartoon; `limit` is the most
    cartoons to draw. One failed drawing does not stop the others; a plan that cannot work
    at all, or the API budget, does.
    """
    result = art.ArtResult()
    drawn = {lesson_id for lesson_id, row in states(conn).items() if row["image_path"]}
    if only:
        todo = []
        for lesson_id in only:
            lesson = find(lesson_id)
            if lesson is None:
                result.failed[lesson_id] = "not a grammar lesson"
            else:
                todo.append(lesson)
    else:
        todo = [
            lesson
            for sec in sections()
            if section is None or sec["id"] == section
            for lesson in sec["lessons"]
            if lesson["id"] not in drawn
        ]
    attempts = 0
    for lesson in todo:
        # `limit` counts cartoons drawn. Lessons that fail are retried first on the next run,
        # so a few stubborn ones must not use up the whole limit: allow twice as many tries.
        if limit is not None and (len(result.drawn) >= limit or attempts >= 2 * limit):
            break
        attempts += 1
        try:
            result.cost_usd += draw_lesson(conn, client, settings, lesson, today)
        except art.ArtError as exc:
            log.warning("No cartoon for %s: %s", lesson["id"], exc)
            result.failed[lesson["id"]] = str(exc)
            continue
        result.drawn.append(lesson["id"])
        if progress:
            progress(lesson["id"])
    return result
