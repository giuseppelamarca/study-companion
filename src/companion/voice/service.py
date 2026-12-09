"""Recordings of the stories: which exist, making one, and the queue the page uses.

A story is recorded once and replayed from its file ever after. The file name carries the
start of `text_hash` (story, examples, model, voice), so a rewritten story or a new voice
gets a new file, and the page may cache a file for good. The page asks for a recording
when a story has none; the request waits in a small queue and a worker thread with its
own database connection records one story at a time, like the cartoon jobs.

Each recording begins with the cartoon's keywords and the Polish word, one by one, then
the story: one request per card (Google's free tier allows ten a day). Where each part is
is found once, when the recording is saved (clips.py), and given to the page with its URL.

Today's words do not wait to be asked for: the web service records them one after the
other as soon as they exist (VoiceKeeper), so opening a story plays it at once.

The natural voice is active only when VOICE is on and a Gemini key is in the environment.
When it is not, nothing here is offered and the page reads the stories with the device
voice, as before.
"""

from __future__ import annotations

import collections
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from .. import db
from ..config import Settings
from ..polish import content, grammar
from . import clips as cutter
from . import director, gemini, script

log = logging.getLogger(__name__)

KINDS = ("word", "grammar")
URL_PREFIX = "/media/voice/"
FILE_NAME = re.compile(r"^(?:word|grammar)-[a-z0-9]+(?:-[a-z0-9]+)*-[0-9a-f]{12}(?:-[0-9a-f]{8})?\.(?:wav|mp3)$")
MIME = {"wav": "audio/wav", "mp3": "audio/mpeg"}
COUNT_SETTING = "voice.count"  # {"day": ISO date, "count": recordings made that day}
GOOGLE_LIMIT_SETTING = "voice.google_limit"  # until when Google's daily quota is used up (UTC)
MAX_WAITING = 5
QUEUE_FULL = "Several stories are being recorded already. Try again in a minute."
FAILED = "Something went wrong while recording. See the service log."


def voice_dir(settings: Settings) -> Path:
    return settings.data_dir / "media" / "voice"


def active(settings: Settings) -> bool:
    return settings.voice and bool(gemini.api_key())


# ---------- what is read ----------


@dataclass
class Item:
    kind: str
    item_id: str
    label: str  # the word, or the lesson id: for the command line
    story: str
    example_pl: str = ""
    example_translation: str = ""
    language: str = ""
    keywords: list[str] = field(default_factory=list)
    # What the cartoon says on its beats: each keyword of its chain, then the Polish word.
    # None when the chain cannot be matched one to one (a link without a keyword).
    cartoon_keywords: list[str] | None = None
    cartoon_word: str = ""


def _sayable(word: Any) -> bool:
    """Whether a keyword leaves something to say once written as the cartoon says it:
    "(drool)", "..." or "<laugh>" alone would be an item with no speech in it, and the
    recording would hold one region fewer than the clips expect."""
    return isinstance(word, str) and any(c.isalnum() for c in script.speakable(word))


def _all_said(words: list[Any]) -> list[str] | None:
    return [str(w) for w in words] if words and all(_sayable(w) for w in words) else None


def word_item(row: sqlite3.Row) -> Item | None:
    if not (row["scene"] or "").strip():
        return None
    keywords: list[str] = []
    try:
        chain = json.loads(row["sound_parts"]) if row["sound_parts"] else None
    except ValueError:
        chain = None
    if isinstance(chain, list):
        keywords = [str(p["keyword"]) for p in chain if isinstance(p, dict) and p.get("keyword")]
    if not keywords and row["sound_alike"]:
        keywords = [row["sound_alike"]]
    # As the page does: the chain's keywords when there is a chain, else the one sound-alike.
    if isinstance(chain, list):
        said = _all_said([p.get("keyword") if isinstance(p, dict) else None for p in chain])
    else:
        said = _all_said([row["sound_alike"]])
    return Item(
        kind="word",
        item_id=str(row["id"]),
        label=row["polish"],
        story=row["scene"],
        example_pl=row["example_pl"] or "",
        example_translation=row["example_translation"] or "",
        language=row["story_language"] or "",
        keywords=keywords,
        cartoon_keywords=said,
        cartoon_word=row["polish"] or "",
    )


def lesson_item(lesson: dict[str, Any]) -> Item | None:
    if not str(lesson.get("story") or "").strip():
        return None
    examples = lesson.get("examples") or [{}]
    return Item(
        kind="grammar",
        item_id=lesson["id"],
        label=lesson["id"],
        story=lesson["story"],
        example_pl=examples[0].get("pl", ""),
        example_translation=examples[0].get("it", ""),
        language=content.LANGUAGE,
        keywords=[link["keyword"] for link in lesson.get("chain") or [] if link.get("keyword")],
        cartoon_keywords=_all_said([link.get("keyword") for link in lesson.get("chain") or []]),
        cartoon_word=examples[0].get("pl", ""),  # what grammar.js asCard puts in card.polish
    )


def load_item(conn: sqlite3.Connection, kind: str, item_id: Any) -> Item | None:
    """The story to record, or None when there is no such word or lesson (or no story)."""
    if kind == "word":
        text = str(item_id).strip()
        if not re.fullmatch(r"[0-9]{1,12}", text):  # isdigit() takes "²", which int() refuses
            return None
        row = conn.execute("SELECT * FROM words WHERE id = ?", (int(text),)).fetchone()
        return word_item(row) if row else None
    if kind == "grammar" and isinstance(item_id, str) and len(item_id) <= 100:
        lesson = grammar.find(item_id)
        return lesson_item(lesson) if lesson else None
    return None


# ---------- which recordings are fresh ----------


def current_voice(conn: sqlite3.Connection, settings: Settings) -> str:
    """The voice id recordings are made with now, without asking Google: the name's cached
    id, or the fallback until the name has been found (recording looks it up first)."""
    return (
        gemini.cached_voice(conn, settings.voice_name)
        or gemini.prebuilt(settings.voice_fallback_name)
        or settings.voice_fallback_name
    )


def lead_of(item: Item, settings: Settings) -> tuple[list[str], str] | None:
    """(keywords, Polish word) recorded before the story, or None: the story alone
    (VOICE_KEYWORDS=off, or nothing the cartoon could say)."""
    if not settings.voice_keywords or not item.cartoon_keywords or not _sayable(item.cartoon_word):
        return None
    return item.cartoon_keywords, item.cartoon_word


def text_hash(item: Item, model: str, voice: str, lead: tuple[list[str], str] | None = None) -> str:
    parts: list[Any] = [item.story, item.example_pl, item.example_translation, model, voice, script.SCRIPT_VERSION]
    if lead:
        parts += [list(lead[0]), lead[1]]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def file_name(item: Item, hash_: str, extension: str, data: bytes) -> str:
    """The text's hash, then the take's own: a new take of the same text (`voice record
    --again`) gets a new name, since the browser keeps a file it has fetched for good."""
    safe = re.sub(r"[^a-z0-9]+", "-", item.item_id.lower()).strip("-")[:60].strip("-") or "x"
    take = hashlib.sha256(data).hexdigest()[:8]
    return f"{item.kind}-{safe}-{hash_[:12]}-{take}.{extension}"


def get_track(conn: sqlite3.Connection, kind: str, item_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM voice_tracks WHERE kind = ? AND item_id = ?", (kind, item_id)
    ).fetchone()


def tracks(conn: sqlite3.Connection, kind: str) -> dict[str, sqlite3.Row]:
    return {r["item_id"]: r for r in conn.execute("SELECT * FROM voice_tracks WHERE kind = ?", (kind,))}


def fresh_url(settings: Settings, item: Item, track: sqlite3.Row | None, voice: str) -> str | None:
    """The recording's URL if it was made from this very text, chain, model and voice."""
    lead = lead_of(item, settings)
    if track is None or not track["path"] or track["text_hash"] != text_hash(item, settings.voice_model, voice, lead):
        return None
    if not FILE_NAME.match(track["path"]) or not (voice_dir(settings) / track["path"]).is_file():
        return None
    return URL_PREFIX + track["path"]


def stored_clips(item: Item, settings: Settings, track: sqlite3.Row | None) -> dict[str, Any] | None:
    """Where the keywords, the word and the story are in the recording, as the page gets
    them; None when the cut failed or the recording holds the story alone."""
    lead = lead_of(item, settings)
    if lead is None or track is None or not track["clips"]:
        return None
    try:
        value = json.loads(track["clips"])
    except ValueError:
        return None
    return cutter.from_json(value, len(lead[0]))


Voice = tuple[str, dict[str, Any] | None]  # (URL, clips)


def fresh_voice(settings: Settings, item: Item, track: sqlite3.Row | None, voice: str) -> Voice | None:
    url = fresh_url(settings, item, track, voice)
    return (url, stored_clips(item, settings, track)) if url else None


def word_voices(conn: sqlite3.Connection, settings: Settings, rows: Iterable[sqlite3.Row]) -> dict[int, Voice]:
    """{word id: (URL, clips)} of the cards' fresh recordings; empty when the voice is not active."""
    if not active(settings):
        return {}
    have, voice, found = tracks(conn, "word"), current_voice(conn, settings), {}
    for row in rows:
        item = word_item(row)
        fresh = item and fresh_voice(settings, item, have.get(item.item_id), voice)
        if fresh:
            found[row["id"]] = fresh
    return found


def lesson_voices(conn: sqlite3.Connection, settings: Settings) -> dict[str, Voice]:
    """{lesson id: (URL, clips)} of every lesson's fresh recording."""
    if not active(settings):
        return {}
    have, voice, found = tracks(conn, "grammar"), current_voice(conn, settings), {}
    for lesson in grammar.all_lessons():
        item = lesson_item(lesson)
        fresh = item and fresh_voice(settings, item, have.get(item.item_id), voice)
        if fresh:
            found[lesson["id"]] = fresh
    return found


def word_urls(conn: sqlite3.Connection, settings: Settings, rows: Iterable[sqlite3.Row]) -> dict[int, str]:
    """{word id: URL} of the cards' fresh recordings."""
    return {k: v[0] for k, v in word_voices(conn, settings, rows).items()}


def lesson_urls(conn: sqlite3.Connection, settings: Settings) -> dict[str, str]:
    """{lesson id: URL} of every lesson's fresh recording."""
    return {k: v[0] for k, v in lesson_voices(conn, settings).items()}


# ---------- the daily limits ----------


def made_on(conn: sqlite3.Connection, day: date) -> int:
    try:
        saved = json.loads(db.get_setting(conn, COUNT_SETTING) or "{}")
    except ValueError:
        return 0
    return int(saved.get("count") or 0) if saved.get("day") == day.isoformat() else 0


def count_one(conn: sqlite3.Connection, day: date) -> None:
    db.set_setting(conn, COUNT_SETTING, json.dumps({"day": day.isoformat(), "count": made_on(conn, day) + 1}))


def clock() -> datetime:
    return datetime.now(timezone.utc)


def note_google_limit(conn: sqlite3.Connection, retry_after: float | None = None, now: datetime | None = None) -> None:
    """Google's daily quota is used: remember until when, so nothing more is tried before.

    Google usually says how long to wait. Otherwise: its day starts at midnight Pacific
    time, 08:00 UTC in winter (an hour earlier in summer; waiting that hour costs little).
    """
    now = now or clock()
    if retry_after and retry_after > 0:
        until = now + timedelta(seconds=min(retry_after, 26 * 3600) + 60)
    else:
        until = now.replace(hour=8, minute=5, second=0, microsecond=0)
        if until <= now:
            until += timedelta(days=1)
    db.set_setting(conn, GOOGLE_LIMIT_SETTING, until.isoformat(timespec="seconds"))


def google_limited_until(conn: sqlite3.Connection, now: datetime | None = None) -> datetime | None:
    """When Google's quota starts again, if it is used up now."""
    try:
        until = datetime.fromisoformat(db.get_setting(conn, GOOGLE_LIMIT_SETTING) or "")
    except ValueError:
        return None
    if until.tzinfo is None:  # not a moment we wrote
        return None
    return until if (now or clock()) < until else None


def _about(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"about {minutes} min"
    hours, rest = divmod(round(minutes / 5) * 5, 60)
    return f"about {hours} h {rest} min" if rest else f"about {hours} h"


def limit_message(
    conn: sqlite3.Connection, settings: Settings, day: date, now: datetime | None = None
) -> str | None:
    """Why nothing more is recorded for now, or None."""
    now = now or clock()
    until = google_limited_until(conn, now)
    if until:
        return f"{gemini.DAILY_LIMIT} It starts again in {_about((until - now).total_seconds())}."
    if made_on(conn, day) >= settings.voice_max_per_day:
        return (
            f"Today's {settings.voice_max_per_day} recordings are made (VOICE_MAX_PER_DAY); "
            "more tomorrow."
        )
    return None


# ---------- making a recording ----------


@dataclass
class Recording:
    item: Item
    seconds: float | None
    tags: int
    script_by: str  # "ai" or "plain"
    path: Path
    url: str
    keywords: int = 0  # keywords recorded before the story (0: the story alone)
    clips: dict[str, Any] | None = None  # where they are; None when they could not be cut


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_atomic(path: Path, data: bytes) -> None:
    """Written under a temporary name and renamed, so the page never gets half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save_error(conn: sqlite3.Connection, item: Item, message: str) -> None:
    """Remember a failed attempt for the page. A recording made before stays where it is."""
    now = _now()
    conn.execute(
        "INSERT INTO voice_tracks (kind, item_id, state, error, created_at, updated_at) "
        "VALUES (?, ?, 'error', ?, ?, ?) ON CONFLICT (kind, item_id) DO UPDATE SET "
        "state = 'error', error = excluded.error, updated_at = excluded.updated_at",
        (item.kind, item.item_id, message, now, now),
    )
    conn.commit()


def record(
    conn: sqlite3.Connection,
    settings: Settings,
    item: Item,
    today: date,
    *,
    client: Any = None,
    opener: gemini.Opener | None = None,
) -> Recording:
    """Write the script, record it, save the file and the row. Raises gemini's errors."""
    key = gemini.api_key()
    if not settings.voice or not key:
        raise gemini.VoiceOff(gemini.NO_KEY)
    reason = limit_message(conn, settings, today)
    if reason:
        raise gemini.VoiceDailyLimit(reason)
    opener = opener or urllib.request.urlopen
    try:
        voice = gemini.resolve_voice(
            settings.voice_name, key, fallback=settings.voice_fallback_name, conn=conn, opener=opener
        )
        segments, script_by = director.write_script(
            conn, settings, today, item.story, item.language, item.keywords, client
        )
        story = script.full_script(segments, item.example_pl, item.example_translation)
        lead = lead_of(item, settings)
        # The clips are cut from the PCM, so a recording with the keywords is always WAV.
        full = (script.lead_segments(*lead) if lead else []) + story
        audio = gemini.synthesize(
            full, voice=voice, model=settings.voice_model, fmt="wav" if lead else settings.voice_format,
            key=key, opener=opener,
        )
    except gemini.VoiceDailyLimit as exc:
        note_google_limit(conn, exc.retry_after)
        raise gemini.VoiceDailyLimit(limit_message(conn, settings, today) or str(exc), exc.retry_after) from exc
    except gemini.VoiceOff:
        raise
    except gemini.VoiceError as exc:
        save_error(conn, item, str(exc))
        raise

    found = None
    if lead:
        cut = cutter.cut(audio.data, len(lead[0])) if audio.mime == "audio/wav" else None
        if cut is None:
            # Still kept: the story is then read from the start (keywords first, harmless)
            # and the cartoon keeps the device voice for this card.
            log.warning(
                "Voice %s %s: the keywords could not be cut (%d speech regions)",
                item.kind, item.item_id, len(cutter.speech_regions(audio.data)) if audio.mime == "audio/wav" else 0,
            )
        else:
            found = cut.to_json()
    hash_ = text_hash(item, settings.voice_model, voice, lead)
    name = file_name(item, hash_, audio.extension, audio.data)
    path = voice_dir(settings) / name
    write_atomic(path, audio.data)
    old = get_track(conn, item.kind, item.item_id)
    now = _now()
    conn.execute(
        "INSERT INTO voice_tracks (kind, item_id, text_hash, script, script_by, path, mime, seconds, "
        "voice, model, state, error, created_at, updated_at, clips) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready', NULL, ?, ?, ?) ON CONFLICT (kind, item_id) DO UPDATE SET "
        "text_hash = excluded.text_hash, script = excluded.script, script_by = excluded.script_by, "
        "path = excluded.path, mime = excluded.mime, seconds = excluded.seconds, voice = excluded.voice, "
        "clips = excluded.clips, "
        "model = excluded.model, state = 'ready', error = NULL, created_at = excluded.created_at, "
        "updated_at = excluded.updated_at",
        (
            item.kind, item.item_id, hash_, json.dumps(full, ensure_ascii=False), script_by, name,
            audio.mime, audio.seconds, voice, settings.voice_model, now, now,
            json.dumps(found) if found else None,
        ),
    )
    conn.commit()
    # The old file goes only once the new one is saved: the page never loses its recording.
    if old is not None and old["path"] and old["path"] != name and FILE_NAME.match(old["path"]):
        (voice_dir(settings) / old["path"]).unlink(missing_ok=True)
    count_one(conn, today)
    return Recording(
        item, audio.seconds, script.count_tags(story), script_by, path, URL_PREFIX + name,
        keywords=len(lead[0]) if lead else 0, clips=found,
    )


# ---------- many at once: the daily job and the command line ----------


@dataclass
class BatchResult:
    recorded: list[Recording] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)  # label -> sentence
    stopped: str | None = None  # why the batch ended early (limit, no key, key refused...)
    limited: bool = False  # it ended on a daily limit: not a failure, it goes on tomorrow


def waiting(
    conn: sqlite3.Connection, settings: Settings, kind: str | None = None, exclude: Iterable[str] = ()
) -> list[Item]:
    """Stories without a fresh recording: words newest first, then lessons in course order."""
    voice, skip, items = current_voice(conn, settings), set(exclude), []
    if kind in (None, "word"):
        have = tracks(conn, "word")
        rows = conn.execute(
            "SELECT * FROM words WHERE source = 'daily' AND scene IS NOT NULL AND scene != '' "
            "ORDER BY added_on DESC, id DESC"
        ).fetchall()
        for row in rows:
            item = word_item(row)
            if item and f"word:{item.item_id}" not in skip and not fresh_url(settings, item, have.get(item.item_id), voice):
                items.append(item)
    if kind in (None, "grammar"):
        have = tracks(conn, "grammar")
        for lesson in grammar.all_lessons():
            item = lesson_item(lesson)
            if item and f"grammar:{item.item_id}" not in skip and not fresh_url(settings, item, have.get(item.item_id), voice):
                items.append(item)
    return items


def record_many(
    conn: sqlite3.Connection,
    settings: Settings,
    items: Iterable[Item],
    today: date,
    *,
    client: Any = None,
    opener: gemini.Opener | None = None,
    limit: int | None = None,
    stop_when_down: bool = False,
    again: bool = False,
    progress: Callable[[Recording], None] | None = None,
) -> BatchResult:
    """Record these stories in order. No key, a refused key or a daily limit end the
    batch. With stop_when_down, so does Google being busy or out of reach (the next story
    would fail the same way). A failure of one story (blocked, refused, bad audio) never
    ends it: the next story is tried, so one bad story cannot hold back all the others."""
    result = BatchResult()
    for item in items:
        if limit is not None and len(result.recorded) >= limit:
            break
        # Recorded meanwhile by the web service (its keeper, or someone opening the story):
        # a second recording would only spend one of the day's requests. `again` is the
        # learner asking for a new take of a story that has one.
        if not again and fresh_url(settings, item, get_track(conn, item.kind, item.item_id), current_voice(conn, settings)):
            continue
        try:
            done = record(conn, settings, item, today, client=client, opener=opener)
        except (gemini.VoiceOff, gemini.VoiceDailyLimit, gemini.VoiceKeyRejected) as exc:
            result.stopped = str(exc)
            result.limited = isinstance(exc, gemini.VoiceDailyLimit)
            break
        except gemini.VoiceError as exc:
            result.failed[item.label] = str(exc)
            if stop_when_down and isinstance(exc, (gemini.VoiceBusy, gemini.VoiceUnreachable)):
                result.stopped = str(exc)
                break
            continue
        result.recorded.append(done)
        if progress:
            progress(done)
    return result


def record_daily(
    conn: sqlite3.Connection, settings: Settings, today: date, *, client: Any = None, opener: gemini.Opener | None = None
) -> BatchResult:
    """The daily job's voice step: today's new words, then a few older stories.

    With VOICE_AHEAD on, today's words belong to the web service (VoiceKeeper), which
    records them as soon as they are saved: recording them here too, from another
    process, would spend two requests on each. Only the older stories are recorded then."""
    voice = current_voice(conn, settings)
    have = tracks(conn, "word")
    new = [
        item
        for row in db.cards_for_day(conn, today)
        if (item := word_item(row)) and not fresh_url(settings, item, have.get(item.item_id), voice)
    ]
    older = waiting(conn, settings, exclude=[f"word:{i.item_id}" for i in new])
    if settings.voice_ahead:
        new = []
    # A story Google would not read stays out of the backfill: asking again each day would
    # only spend one of its places. `voice record --again` still tries it.
    blocked = {
        (r["kind"], r["item_id"])
        for r in conn.execute("SELECT kind, item_id FROM voice_tracks WHERE state = 'error' AND error = ?", (gemini.BLOCKED,))
    }
    older = [i for i in older if (i.kind, i.item_id) not in blocked]
    todo = new + older[: settings.voice_backfill_per_day]
    return record_many(conn, settings, todo, today, client=client, opener=opener, stop_when_down=True)


def summary(conn: sqlite3.Connection, settings: Settings, today: date) -> dict[str, Any]:
    """The counts `companion voice status` prints."""
    voice = current_voice(conn, settings)
    recorded = waiting_count = without_clips = 0
    for kind, items in (
        ("word", [word_item(r) for r in conn.execute("SELECT * FROM words WHERE source = 'daily'")]),
        ("grammar", [lesson_item(lesson) for lesson in grammar.all_lessons()]),
    ):
        have = tracks(conn, kind)
        for item in items:
            if item is None:
                continue
            track = have.get(item.item_id)
            if fresh_url(settings, item, track, voice):
                recorded += 1
                if lead_of(item, settings) and stored_clips(item, settings, track) is None:
                    without_clips += 1
            else:
                waiting_count += 1
    failed = conn.execute("SELECT COUNT(*) FROM voice_tracks WHERE state = 'error'").fetchone()[0]
    return {
        "recorded": recorded,
        "without_clips": without_clips,  # recordings whose keywords could not be cut
        "waiting": waiting_count,
        "failed": failed,
        "today": made_on(conn, today),
        "max_per_day": settings.voice_max_per_day,
        "limit": limit_message(conn, settings, today),
    }


# ---------- the page's requests: a small queue, one recording at a time ----------


def default_client() -> Any:
    import anthropic

    return anthropic.Anthropic()


class VoiceJobs:
    def __init__(
        self,
        settings: Settings,
        client_factory: Callable[[], Any] = default_client,
        today: Callable[[], date] = date.today,
        opener: gemini.Opener | None = None,
    ) -> None:
        self.settings = settings
        self.client_factory = client_factory
        self.today = today
        self.opener = opener
        self._lock = threading.Lock()
        self._queue: collections.deque[tuple[str, str]] = collections.deque()
        self._current: tuple[str, str] | None = None
        self._thread: threading.Thread | None = None

    def state(self, kind: str, item_id: str) -> str | None:
        """"recording" while it is queued or being recorded, else None."""
        with self._lock:
            key = (kind, item_id)
            return "recording" if key == self._current or key in self._queue else None

    def busy(self) -> bool:
        """Whether anything is queued or being recorded."""
        with self._lock:
            # Not "something is queued": a worker that ended badly leaves its queue behind,
            # and only a new start() wakes one up again.
            return self._thread is not None

    def start(self, kind: str, item_id: str) -> bool:
        """Queue a recording. True if it is queued or recording now; False if the queue is full."""
        with self._lock:
            key = (kind, item_id)
            if key != self._current and key not in self._queue:
                if len(self._queue) >= MAX_WAITING:
                    return False
                self._queue.append(key)
            # Also when it was queued already: a worker that ended badly left it waiting.
            if self._thread is None and self._queue:
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()
            return True

    def _client(self) -> Any:
        if self.settings.polish_backend != "api" or self.settings.voice_script != "ai":
            return None
        try:
            return self.client_factory()
        except Exception as exc:  # noqa: BLE001 - without Claude the story is read as it is
            log.warning("No Messages API client for the voice script: %s", type(exc).__name__)
            return None

    def _run(self) -> None:
        conn = None
        try:
            conn = db.connect(self.settings.db_path)
            client = self._client()
            while True:
                with self._lock:
                    if not self._queue:
                        self._current = None
                        self._thread = None
                        return
                    self._current = self._queue.popleft()
                self._one(conn, client, *self._current)
        finally:
            with self._lock:
                self._current = None
                self._thread = None
            if conn is not None:
                conn.close()

    def _one(self, conn: sqlite3.Connection, client: Any, kind: str, item_id: str) -> None:
        """Record one story. Nothing raised here may end the worker: the stories queued
        after it would stay "recording" for good (a locked database while the daily job
        writes, say)."""
        item = None
        try:
            item = load_item(conn, kind, item_id)
            if item is not None:
                record(conn, self.settings, item, self.today(), client=client, opener=self.opener)
        except gemini.VoiceError:
            pass  # remembered in the row (or the daily limit setting) for the page
        except Exception:  # noqa: BLE001 - the page must learn how it ended
            log.exception("Voice recording failed")
            if item is not None:
                try:
                    save_error(conn, item, FAILED)
                except Exception:  # noqa: BLE001 - the next story must still be recorded
                    log.exception("Could not save the voice error")

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)


# ---------- ahead of time: today's words, as soon as they exist ----------

KEEP_EVERY = 20.0  # seconds between two looks when there is nothing to record
KEEP_BUSY = 2.0  # ... and while a recording is being made
KEEP_REST = 5 * 60.0  # after a recording that did not come out, nothing is tried this long
TRY_AGAIN_AFTER = 30 * 60.0  # ... and that word is left alone this long,
TRIES_A_DAY = 2  # then tried once more and no more: opening its story still asks again
KEEPER_SETTING = "voice.ahead"  # {"day", "tries": {word id: [times, when]}, "rest_until"}


class VoiceKeeper:
    """Records today's words before anyone opens them, so a story never waits.

    Every few seconds it looks at today's cards and hands the first one without a fresh
    recording to the page's own queue: one at a time and only when that queue is empty,
    so a story the learner asks for waits behind one recording at most. It stops at the
    daily limits and goes on by itself when they end.

    Only today's words. On Google's free tier (ten recordings a day) the older stories are
    left to whoever opens them; `companion voice record` records them by hand.

    What it tried today is kept in the database, with the time of day: a restart of the
    service (every deploy is one) must not give a failing word two more tries.
    """

    def __init__(
        self,
        settings: Settings,
        jobs: VoiceJobs,
        today: Callable[[], date] = date.today,
        *,
        every: float = KEEP_EVERY,
        busy_every: float = KEEP_BUSY,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.jobs = jobs
        self.today = today
        self.every = every
        self.busy_every = busy_every
        self.now = now
        self._day: date | None = None
        self._tried: dict[str, tuple[int, float]] = {}  # word id -> (times, when last)
        self._last: str | None = None  # the word handed to the queue, until its end is seen
        self._rest_until = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def next_word(self, conn: sqlite3.Connection) -> str | None:
        """Queue the next of today's words that has no recording. Its id, or None when
        there is nothing to do now (all recorded, the queue at work, a limit, a rest)."""
        if not active(self.settings) or self.jobs.busy():
            return None
        today, now = self.today(), self.now()
        if today != self._day:
            self._load(conn, today, now)
        voice = current_voice(conn, self.settings)
        last, self._last = self._last, None
        if limit_message(conn, self.settings, today):
            # A limit is not the word's fault: its try is not held against it.
            if last is not None and not self._recorded(conn, last, voice):
                self._tried.pop(last, None)
                self._save(conn)
            return None
        if last is not None and not self._recorded(conn, last, voice):
            track = get_track(conn, "word", last)
            if track is not None and track["state"] == "ready":
                # Recorded, yet not what the page would play: asking again would spend a
                # recording each time for nothing.
                log.warning("Voice keeper: word %s was recorded but its recording is not used", last)
                self._tried[last] = (TRIES_A_DAY, now)
            self._rest_until = now + KEEP_REST
            self._save(conn)
        if now < self._rest_until:
            return None
        have = tracks(conn, "word")
        for row in db.cards_for_day(conn, today):
            item = word_item(row)
            if item is None:
                continue
            track = have.get(item.item_id)
            if fresh_url(self.settings, item, track, voice):
                continue
            if track is not None and track["state"] == "error" and track["error"] == gemini.BLOCKED:
                continue  # Google will not read it: asking again only spends a recording
            times, when = self._tried.get(item.item_id, (0, 0.0))
            if times >= TRIES_A_DAY or (times and now - when < TRY_AGAIN_AFTER):
                continue
            if not self.jobs.start("word", item.item_id):
                return None
            self._tried[item.item_id] = (times + 1, now)
            self._last = item.item_id
            self._save(conn)
            return item.item_id
        return None

    def _load(self, conn: sqlite3.Connection, today: date, now: float) -> None:
        """A new day (or a new process): what was tried today, if anything was."""
        self._day, self._tried, self._last, self._rest_until = today, {}, None, 0.0
        try:
            saved = json.loads(db.get_setting(conn, KEEPER_SETTING) or "{}")
            if saved.get("day") != today.isoformat():
                return
            tried = {str(k): (int(v[0]), float(v[1])) for k, v in saved["tries"].items()}
            # Never longer than a rest lasts, whatever the clock did meanwhile.
            rest_until = min(float(saved.get("rest_until") or 0.0), now + KEEP_REST)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return  # not something we wrote: as if nothing had been tried
        self._tried, self._rest_until = tried, rest_until

    def _save(self, conn: sqlite3.Connection) -> None:
        db.set_setting(conn, KEEPER_SETTING, json.dumps({
            "day": self._day.isoformat() if self._day else "",
            "tries": {k: list(v) for k, v in self._tried.items()},
            "rest_until": self._rest_until,
        }))

    def _recorded(self, conn: sqlite3.Connection, item_id: str, voice: str) -> bool:
        item = load_item(conn, "word", item_id)
        # A word that is gone (or lost its story) has nothing left to record.
        return item is None or bool(fresh_url(self.settings, item, get_track(conn, "word", item_id), voice))

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True, name="voice-keeper")
            self._thread.start()

    def stop(self, timeout: float | None = 5.0) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout)

    def _run(self) -> None:
        conn = None
        try:
            while not self._stop.is_set():
                wait = self.every
                try:
                    if conn is None:
                        conn = db.connect(self.settings.db_path)
                    if self.next_word(conn) or self.jobs.busy():
                        wait = self.busy_every
                except Exception:  # noqa: BLE001 - a locked database, say: the next look tries again
                    log.exception("Voice keeper: a look failed")
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:  # noqa: BLE001
                            pass
                        conn = None
                self._stop.wait(wait)
        finally:
            if conn is not None:
                conn.close()


def answer(
    state: str, url: str | None = None, message: str = "", clips: dict[str, Any] | None = None
) -> dict[str, Any]:
    """`clips`: where the keywords, the word and the story are in the recording; null when
    there is none or they could not be cut (the story then starts at 0)."""
    return {"state": state, "url": url, "message": message, "clips": clips}


def page_state(
    conn: sqlite3.Connection,
    settings: Settings,
    jobs: VoiceJobs,
    kind: str,
    item_id: Any,
    today: date,
    *,
    start: bool,
) -> dict[str, Any]:
    """What /api/voice answers. LookupError for an unknown kind or id."""
    item = load_item(conn, kind, item_id) if kind in KINDS else None
    if item is None:
        raise LookupError("No such story.")
    if not active(settings):
        return answer("off")
    # The job's state is read before the row: a recording that ends in between is then
    # seen as ready, never as "none" (which the page would take for a failure).
    busy = jobs.state(item.kind, item.item_id)
    track = get_track(conn, item.kind, item.item_id)
    url = fresh_url(settings, item, track, current_voice(conn, settings))
    if url:
        return answer("ready", url, clips=stored_clips(item, settings, track))
    if busy:
        return answer("recording")
    reason = limit_message(conn, settings, today)
    if reason:
        return answer("limit", message=reason)
    if not start:
        if track is not None and track["state"] == "error":
            return answer("error", message=track["error"] or FAILED)
        return answer("none")
    if jobs.start(item.kind, item.item_id):
        return answer("recording")
    return answer("error", message=QUEUE_FULL)
