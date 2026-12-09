"""SQLite storage shared by both tools: settings, the word memory and the usage log."""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from datetime import date
from typing import Any
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Every Polish word the learner has: generated daily cards and imported known words.
-- `polish` is the normalized dictionary form and is what "already known" is checked against.
CREATE TABLE IF NOT EXISTS words (
    id                  INTEGER PRIMARY KEY,
    polish              TEXT NOT NULL UNIQUE,
    translation         TEXT,
    part_of_speech      TEXT,
    example_pl          TEXT,
    example_translation TEXT,
    sound_alike         TEXT,              -- keyword that sounds like the Polish word
    sound_alike_language TEXT,
    sound_parts         TEXT,              -- the keyword chain (JSON): [{part, keyword}, ...]
    story_language      TEXT,              -- language of scene and translations (e.g. Italian)
    scene               TEXT,
    image_prompt        TEXT,
    image_path          TEXT,              -- picture file, relative to data_dir/images
    image_alt           TEXT,              -- one-sentence description of the picture
    image_sound         TEXT,              -- the cartoon's soundtrack (JSON), checked by art.py
    source              TEXT NOT NULL,     -- 'daily' | 'import'
    added_on            TEXT NOT NULL,     -- ISO date
    box                 INTEGER NOT NULL DEFAULT 0,
    due_on              TEXT,              -- ISO date of the next review; NULL = not scheduled
    last_mark           TEXT               -- 'knew' | 'shaky' | 'forgot'
);
CREATE INDEX IF NOT EXISTS words_added_on ON words (added_on);
CREATE INDEX IF NOT EXISTS words_due_on ON words (due_on);

-- What the app keeps for each grammar lesson (the lessons themselves ship as files, see
-- polish/content.py): its cartoon and the learner's reviews.
CREATE TABLE IF NOT EXISTS grammar_state (
    lesson_id   TEXT PRIMARY KEY,
    image_path  TEXT,
    image_alt   TEXT,
    image_sound TEXT,
    box         INTEGER NOT NULL DEFAULT 0,
    due_on      TEXT,
    last_mark   TEXT
);

-- One row per API call, so the cost guard can add up today's spend.
CREATE TABLE IF NOT EXISTS usage_log (
    id                 INTEGER PRIMARY KEY,
    ts                 TEXT NOT NULL,
    day                TEXT NOT NULL,
    job                TEXT NOT NULL,
    model              TEXT NOT NULL,
    input_tokens       INTEGER NOT NULL,
    output_tokens      INTEGER NOT NULL,
    cache_read_tokens  INTEGER NOT NULL,
    cache_write_tokens INTEGER NOT NULL,
    cost_usd           REAL NOT NULL,
    request_id         TEXT
);
CREATE INDEX IF NOT EXISTS usage_log_day ON usage_log (day);

-- One study session per page being studied. The conversation itself lives in the Agent
-- SDK's transcript (found again through sdk_session_id); study_messages is the copy the
-- side panel shows.
CREATE TABLE IF NOT EXISTS study_sessions (
    id             TEXT PRIMARY KEY,
    title          TEXT NOT NULL,
    url            TEXT NOT NULL,
    source_chars   INTEGER NOT NULL,
    status         TEXT NOT NULL,        -- 'working' | 'ready' | 'error'
    error          TEXT,
    sdk_session_id TEXT,
    depth          INTEGER NOT NULL DEFAULT 0,   -- how many "more detail" levels so far
    sdk_cost_usd   REAL NOT NULL DEFAULT 0,      -- the SDK's running cost total for the session
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    copy_kind      TEXT,                 -- saved copy: 'print' (the page printed) | 'pdf' (a PDF)
    copy_bytes     INTEGER,
    copy_at        TEXT
);
CREATE TABLE IF NOT EXISTS study_messages (
    id         INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES study_sessions (id) ON DELETE CASCADE,
    role       TEXT NOT NULL,            -- 'user' | 'assistant'
    kind       TEXT NOT NULL,            -- 'overview' | 'deeper' | 'question' | 'add' | 'mindmap'
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    model      TEXT,                     -- assistant messages: the model and effort used
    effort     TEXT
);
CREATE INDEX IF NOT EXISTS study_messages_session ON study_messages (session_id, id);

-- What the reader marks while studying. `kind` says what a mark is and `anchor` (JSON)
-- where it sits, so later kinds fit in this same table, each with its own anchor: 'text'
-- is a passage of a web page, found again by its quote plus the text just before and
-- after it ({"prefix": ..., "suffix": ...}); pen strokes and PDF pages come later.
CREATE TABLE IF NOT EXISTS study_marks (
    id         INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES study_sessions (id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,                -- 'text' (later: pen strokes, PDF marks)
    quote      TEXT NOT NULL DEFAULT '',     -- the marked text exactly; empty for a drawing
    anchor     TEXT NOT NULL DEFAULT '{}',   -- JSON: how to find the place again (and,
                                             -- for text, the heading above it if known)
    color      TEXT NOT NULL,                -- 'yellow' | 'green' | 'blue' | 'pink'
    note       TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS study_marks_session ON study_marks (session_id, id);

-- The mind map made from a session's marks: its structure, keywords and order (JSON). The
-- marks' text, notes and colours are read from study_marks whenever the map is shown.
CREATE TABLE IF NOT EXISTS study_maps (
    session_id TEXT PRIMARY KEY REFERENCES study_sessions (id) ON DELETE CASCADE,
    data       TEXT NOT NULL,
    status     TEXT NOT NULL,                -- 'building' (keywords being written) | 'ready'
    error      TEXT,                         -- shown under the map; the map is still usable
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- A story read aloud by the Gemini voice (voice/): one recording per word card ('word',
-- item_id = the word's id) or grammar lesson ('grammar', item_id = the lesson id). The
-- file is under data_dir/media/voice; text_hash says which text, voice and model it was
-- made from, so a rewritten story is recorded again.
CREATE TABLE IF NOT EXISTS voice_tracks (
    kind       TEXT NOT NULL,
    item_id    TEXT NOT NULL,
    text_hash  TEXT,
    script     TEXT,                         -- JSON: the segments sent, with their tags
    script_by  TEXT,                         -- 'ai' | 'plain'
    path       TEXT,                         -- file name under media/voice; NULL = none yet
    mime       TEXT,
    seconds    REAL,
    voice      TEXT,
    model      TEXT,
    state      TEXT,                         -- 'ready' | 'error'
    error      TEXT,                         -- one sentence for the page
    created_at TEXT,
    updated_at TEXT,
    clips      TEXT,                         -- JSON: where the keywords, the word and the story are
    PRIMARY KEY (kind, item_id)
);
"""

DEFAULT_WORDS_PER_DAY = 5
MIN_WORDS_PER_DAY = 1
MAX_WORDS_PER_DAY = 20


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open the database (creating the file and tables if needed)."""
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    # The web service uses one connection from its event loop and from worker threads.
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after a database was first created."""
    have = {row["name"] for row in conn.execute("PRAGMA table_info(words)")}
    for column in (
        "sound_alike", "sound_alike_language", "image_alt", "image_sound", "sound_parts",
        "story_language",
    ):
        if column not in have:
            conn.execute(f"ALTER TABLE words ADD COLUMN {column} TEXT")
    have = {row["name"] for row in conn.execute("PRAGMA table_info(study_messages)")}
    for column in ("model", "effort"):
        if column not in have:
            conn.execute(f"ALTER TABLE study_messages ADD COLUMN {column} TEXT")
    have = {row["name"] for row in conn.execute("PRAGMA table_info(study_sessions)")}
    for column, kind in (("copy_kind", "TEXT"), ("copy_bytes", "INTEGER"), ("copy_at", "TEXT")):
        if column not in have:
            conn.execute(f"ALTER TABLE study_sessions ADD COLUMN {column} {kind}")
    have = {row["name"] for row in conn.execute("PRAGMA table_info(voice_tracks)")}
    if "clips" not in have:
        conn.execute("ALTER TABLE voice_tracks ADD COLUMN clips TEXT")


def normalize_word(word: str) -> str:
    """Canonical form used for duplicate checks: NFC, trimmed, lower case, single spaces."""
    return " ".join(unicodedata.normalize("NFC", word).strip().lower().split())


# --- settings ---------------------------------------------------------------


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


LEVELS = {
    "A1": "beginner: the first everyday words",
    "A2": "elementary: common words for familiar situations",
    "B1": "intermediate: knows the everyday basics, wants the words that come next",
    "B2": "upper intermediate: wants precise, less common words for work, news and ideas",
    "C1": "advanced: wants nuanced, idiomatic and literary vocabulary",
}
DEFAULT_LEVEL = "A2"


def get_level(conn: sqlite3.Connection) -> str:
    level = get_setting(conn, "polish.level", DEFAULT_LEVEL) or DEFAULT_LEVEL
    return level if level in LEVELS else DEFAULT_LEVEL


def set_level(conn: sqlite3.Connection, level: str) -> None:
    level = level.strip().upper()
    if level not in LEVELS:
        raise ValueError(f"level must be one of {', '.join(LEVELS)}")
    set_setting(conn, "polish.level", level)


# Models the study companion may use, most capable first.
STUDY_MODELS = {
    "claude-fable-5-2": "Fable 5.2: most capable",
    "claude-opus-5-5": "Opus 5.5: very capable",
    "claude-sonnet-5-5": "Sonnet 5.5: fast, cheaper",
}
EFFORTS = {
    "low": "Low: quick",
    "medium": "Medium: balanced",
    "high": "High: careful",
    "xhigh": "Extra high: much longer",
    "max": "Max: no limit, slowest",
}


def get_study_choice(conn: sqlite3.Connection, default_model: str, default_effort: str) -> tuple[str, str]:
    model = get_setting(conn, "study.model", default_model) or default_model
    effort = get_setting(conn, "study.effort", default_effort) or default_effort
    return model, effort


def set_study_choice(conn: sqlite3.Connection, model: str | None, effort: str | None) -> None:
    if model is not None:
        if model not in STUDY_MODELS:
            raise ValueError(f"model must be one of {', '.join(STUDY_MODELS)}")
        set_setting(conn, "study.model", model)
    if effort is not None:
        if effort not in EFFORTS:
            raise ValueError(f"effort must be one of {', '.join(EFFORTS)}")
        set_setting(conn, "study.effort", effort)


def get_words_per_day(conn: sqlite3.Connection) -> int:
    return int(get_setting(conn, "polish.words_per_day", str(DEFAULT_WORDS_PER_DAY)))


def set_words_per_day(conn: sqlite3.Connection, count: int) -> None:
    if not MIN_WORDS_PER_DAY <= count <= MAX_WORDS_PER_DAY:
        raise ValueError(
            f"words per day must be between {MIN_WORDS_PER_DAY} and {MAX_WORDS_PER_DAY}"
        )
    set_setting(conn, "polish.words_per_day", str(count))


# --- words ------------------------------------------------------------------


def known_words(conn: sqlite3.Connection) -> list[str]:
    """Every word the learner already has, sorted so the prompt text is stable."""
    return [r["polish"] for r in conn.execute("SELECT polish FROM words ORDER BY polish")]


def is_known(conn: sqlite3.Connection, word: str) -> bool:
    row = conn.execute("SELECT 1 FROM words WHERE polish = ?", (normalize_word(word),)).fetchone()
    return row is not None


def add_card(conn: sqlite3.Connection, card: dict[str, str], today: date) -> bool:
    """Store a generated card, due for its first review tomorrow. False if already known."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO words (polish, translation, part_of_speech, example_pl, "
        "example_translation, sound_alike, sound_parts, sound_alike_language, scene, "
        "image_prompt, story_language, source, added_on, box, due_on) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'daily', ?, 0, date(?, '+1 day'))",
        (
            normalize_word(card["polish"]),
            card["translation"],
            card["part_of_speech"],
            card["example_pl"],
            card["example_translation"],
            card["sound_alike"],
            json.dumps(card["sound_parts"], ensure_ascii=False) if card.get("sound_parts") else None,
            card["sound_alike_language"],
            card["scene"],
            card["image_prompt"],
            card.get("story_language"),
            today.isoformat(),
            today.isoformat(),
        ),
    )
    conn.commit()
    return cur.rowcount == 1


def update_card(conn: sqlite3.Connection, word_id: int, card: dict[str, Any]) -> None:
    """Replace a card's text, keeping the word, its day and its review progress.

    The picture belongs to the old story, so it is dropped; the next drawing run makes a
    new one from the new story.
    """
    conn.execute(
        "UPDATE words SET translation = ?, part_of_speech = ?, example_pl = ?, "
        "example_translation = ?, sound_alike = ?, sound_parts = ?, sound_alike_language = ?, "
        "scene = ?, image_prompt = ?, story_language = ?, image_path = NULL, image_alt = NULL, "
        "image_sound = NULL WHERE id = ?",
        (
            card["translation"],
            card["part_of_speech"],
            card["example_pl"],
            card["example_translation"],
            card["sound_alike"],
            json.dumps(card["sound_parts"], ensure_ascii=False) if card.get("sound_parts") else None,
            card["sound_alike_language"],
            card["scene"],
            card["image_prompt"],
            card.get("story_language"),
            word_id,
        ),
    )
    conn.commit()


def cards_without_chain(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Daily cards made before the keyword chain: one keyword for the whole word."""
    return conn.execute(
        "SELECT * FROM words WHERE source = 'daily' AND sound_parts IS NULL ORDER BY id"
    ).fetchall()


def keyword_chains(conn: sqlite3.Connection) -> list[tuple[str, list[dict[str, str]]]]:
    """(word, keyword chain) of every daily card that has a chain, the newest card first.

    A chain that cannot be read is skipped: this only feeds a hint in the next request.
    """
    chains = []
    for row in conn.execute(
        "SELECT polish, sound_parts FROM words WHERE source = 'daily' AND sound_parts IS NOT NULL "
        "ORDER BY added_on DESC, id DESC"
    ):
        try:
            chain = json.loads(row["sound_parts"])
        except ValueError:
            continue
        if isinstance(chain, list):
            chains.append((row["polish"], [p for p in chain if isinstance(p, dict)]))
    return chains


def import_known_words(conn: sqlite3.Connection, words: list[str], today: date) -> int:
    """Add words the learner already knows (no card, no reviews). Returns how many were new."""
    added = 0
    for word in words:
        normalized = normalize_word(word)
        if not normalized:
            continue
        cur = conn.execute(
            "INSERT OR IGNORE INTO words (polish, source, added_on) VALUES (?, 'import', ?)",
            (normalized, today.isoformat()),
        )
        added += cur.rowcount
    conn.commit()
    return added


def cards_for_day(conn: sqlite3.Connection, day: date) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM words WHERE source = 'daily' AND added_on = ? ORDER BY id",
        (day.isoformat(),),
    ).fetchall()


def get_word(conn: sqlite3.Connection, word: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM words WHERE polish = ?", (normalize_word(word),)
    ).fetchone()
