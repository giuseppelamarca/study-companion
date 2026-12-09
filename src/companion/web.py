"""The mini PC's web service. Start it with `companion serve`.

- /            the Polish words page, for any browser on the home network or Tailscale
- /api/polish  what that page uses
- /api/study   what the study companion extension uses
- /study       the study sessions page, for a browser such as Safari on the iPad

Two ways to sign in, both with COMPANION_ACCESS_TOKEN: the extension sends it as a Bearer
header; a browser signs in once at /login and then carries it in a cookie.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import math
import re
import shutil
from contextlib import asynccontextmanager
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Annotated, Any, Literal, Union

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from pydantic import (
    BaseModel,
    Discriminator,
    Field,
    StrictInt,
    Tag,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from . import __version__, costs, db
from .config import Settings
from .polish import art, content, grammar, review
from .polish.jobs import GrammarArtJobs, PolishJobs
from .study import store
from .study.agent import SdkStudyAgent, StudyAgent
from .voice import service as voice
from .study.service import (
    MapBusy,
    NoMarks,
    SessionBusy,
    SessionNotFound,
    SourceTooLong,
    StudyService,
)

log = logging.getLogger(__name__)


class NewSession(BaseModel):
    title: str = Field(default="", max_length=500)
    url: str = Field(default="", max_length=4000)
    # The real limit is checked in the service so the error can explain what to do.
    text: str = Field(max_length=5_000_000)


class NewTurn(BaseModel):
    kind: Literal["deeper", "question", "add", "mindmap"]
    # A question is short; "add" carries a whole screen. The service checks each kind.
    text: str = Field(default="", max_length=5_000_000)
    # For a question: the selected passage. For "add": the screen's title.
    quote: str = Field(default="", max_length=8000)


MarkColor = Literal["yellow", "green", "blue", "pink"]
LONE_SURROGATE = re.compile("[\ud800-\udfff]")


CLEAN_DEPTH = 8  # a mark is at most four levels deep; anything deeper is ignored anyway


def _clean_text(value: Any, found: list[bool], depth: int = 0) -> Any:
    """The value with every lone UTF-16 surrogate dropped from its strings. JavaScript cuts
    text in the middle of an emoji now and then, and SQLite cannot store half of one.
    Nesting deeper than any mark is left as it is, so junk cannot exhaust the stack."""
    if isinstance(value, str):
        cleaned = LONE_SURROGATE.sub("", value)
        if cleaned != value:
            found.append(True)
        return cleaned
    if depth >= CLEAN_DEPTH:
        return value
    if isinstance(value, dict):
        deeper = depth + 1
        return {_clean_text(k, found, deeper): _clean_text(v, found, deeper) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean_text(v, found, depth + 1) for v in value]
    return value


class NotAStroke(Exception):
    """An ink mark with nothing to draw: refused with a sentence the extension can show."""


class MarkInput(BaseModel):
    """A mark (or a change to one) as the extension sends it, repaired before it is checked.
    What the repairs changed is in `fixes`, for the log; it is never stored."""

    fixes: SkipJsonSchema[list[str]] = []

    @model_validator(mode="before")
    @classmethod
    def repair_input(cls, data: Any) -> Any:
        found: list[bool] = []
        data = _clean_text(data, found)
        if isinstance(data, dict):
            fixes = ["lone surrogates dropped"] if found else []
            data = cls.repair(dict(data), fixes)
            data["fixes"] = fixes
        return data

    @classmethod
    def repair(cls, data: dict[str, Any], fixes: list[str]) -> dict[str, Any]:
        return data


MAX_HEADING_CHARS = 200


class MarkHeading(BaseModel):
    """The heading above a marked passage on the page, for the mind map. Level 1-6 is an
    h1-h6 (or aria-level); 0 is a line that only looks like a heading (bold, larger)."""

    text: str = Field(min_length=1, max_length=MAX_HEADING_CHARS)
    level: int = Field(default=0, ge=0, le=6)


class TextAnchor(BaseModel):
    """Where a text mark sits: the page text just before and just after the quote."""

    prefix: str = Field(default="", max_length=200)
    suffix: str = Field(default="", max_length=200)
    heading: MarkHeading | None = None


def _repair_heading(heading: Any, fixes: list[str], label: str) -> dict[str, Any] | None:
    """A heading hint made usable, or None (with the reason in fixes) when it is not."""
    if isinstance(heading, dict):
        heading = dict(heading)
        text = heading.get("text")
        if isinstance(text, str):
            text = " ".join(text.split())
            if len(text) > MAX_HEADING_CHARS:
                text = text[:MAX_HEADING_CHARS].rstrip()
                fixes.append(f"{label}.text cut")
            heading["text"] = text
        level = heading.get("level")
        if _number(level) and not (isinstance(level, int) and 0 <= level <= 6):
            heading["level"] = min(max(round(level), 0), 6)
            fixes.append(f"{label}.level clamped")
        elif level is None:  # JavaScript sends NaN as null
            heading["level"] = 0
        elif not _number(level):
            heading["level"] = 0
            fixes.append(f"{label}.level set")
    try:
        return MarkHeading.model_validate(heading).model_dump()
    except ValidationError as exc:
        wrong = ", ".join(".".join(map(str, e["loc"])) or e["type"] for e in exc.errors())
        fixes.append(f"{label} dropped ({wrong})")
        return None


class NewPageMark(MarkInput):
    kind: Literal["text"] = "text"
    quote: str = Field(max_length=5000)
    anchor: TextAnchor = Field(default_factory=TextAnchor)
    color: MarkColor = "yellow"
    note: str = Field(default="", max_length=4000)

    @classmethod
    def repair(cls, data: dict[str, Any], fixes: list[str]) -> dict[str, Any]:
        # The heading above the passage only helps the mind map: a bad one is cut or
        # dropped, never a reason to refuse the mark.
        anchor = data.get("anchor")
        if isinstance(anchor, dict) and anchor.get("heading") is not None:
            anchor = data["anchor"] = dict(anchor)
            heading = _repair_heading(anchor["heading"], fixes, "anchor.heading")
            if heading is None:
                anchor.pop("heading")
            else:
                anchor["heading"] = heading
        return data


# Ink: one pen stroke per mark. Its points are relative to an origin, and the anchors say
# where that origin goes on a later visit: next to a character of the page text (so the
# stroke follows the text when the page reflows), at a picture or other element (so it
# follows the element), or, failing both, at the same place in the document.
InkColor = Literal["red", "blue", "green", "black"]
COORD_LIMIT = 1_000_000
Coord = Annotated[float, Field(allow_inf_nan=False, ge=-COORD_LIMIT, le=COORD_LIMIT)]
# A very long page can put a stroke more than a million pixels down.
DocCoord = Annotated[float, Field(allow_inf_nan=False, ge=-1_000_000_000, le=1_000_000_000)]
MAX_INK_POINTS = 2000  # per stroke; the extension thins longer strokes
MAX_COPY_BYTES = 60_000_000  # a saved copy of a page, or a studied PDF


class InkTextRef(BaseModel):
    """The character the stroke is tied to: found again like a text mark."""

    exact: str = Field(min_length=1, max_length=80)  # the word it is in
    prefix: str = Field(default="", max_length=200)
    suffix: str = Field(default="", max_length=200)
    at: int = Field(default=0, ge=0, le=80)  # which character of the word
    dx: Coord  # the stroke's origin from that character's top left corner, CSS pixels
    dy: Coord
    h: float = Field(gt=0, le=2000)  # the character's height then: the stroke scales with the text


class InkElementRef(BaseModel):
    """A picture, video, canvas or drawing the stroke is on: it scales with its width."""

    tag: str = Field(min_length=1, max_length=40)
    path: str = Field(default="", max_length=1000)
    src: str = Field(default="", max_length=2000)
    index: int = Field(default=0, ge=0, le=100_000)
    dx: Coord
    dy: Coord
    w: float = Field(gt=0, le=100_000)


class InkDocRef(BaseModel):
    """The stroke's origin in document coordinates: used when nothing else is found."""

    x: DocCoord
    y: DocCoord
    vw: float = Field(default=0, ge=0, le=100_000)  # the width of the window then


class InkAnchor(BaseModel):
    # Ink belongs to what it was drawn on: the live page, or the session's saved copy.
    surface: Literal["page", "copy"] = "page"
    width: float = Field(ge=0.5, le=40)
    # x, y, pressure for every point, relative to the origin; pressure 0..1.
    points: list[Coord] = Field(min_length=3, max_length=3 * MAX_INK_POINTS)
    text: InkTextRef | None = None
    element: InkElementRef | None = None
    doc: InkDocRef

    @field_validator("points")
    @classmethod
    def whole_points(cls, points: list[float]) -> list[float]:
        if len(points) % 3:
            raise ValueError("points come in threes: x, y and pressure")
        return points


def _number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    # A JSON integer can be too big for a float, and math.isfinite would raise on it.
    return isinstance(value, int) or math.isfinite(value)


def _cut(data: dict[str, Any], name: str, limit: int, fixes: list[str], label: str) -> None:
    """Shorten an over-long string. The text before a place keeps its end, the rest their start."""
    value = data.get(name)
    if isinstance(value, str) and len(value) > limit:
        data[name] = value[-limit:] if name == "prefix" else value[:limit]
        fixes.append(f"{label} cut")


def _usable_points(points: Any, fixes: list[str]) -> list[float]:
    if not isinstance(points, list) or len(points) % 3:
        raise NotAStroke("The stroke's points are not usable.")
    if len(points) > 3 * 10 * MAX_INK_POINTS:  # far more than any pen gives: not worth thinning
        raise NotAStroke("The stroke has too many points.")
    triples = [points[i : i + 3] for i in range(0, len(points), 3)]
    good = [t for t in triples if all(_number(v) and abs(v) <= COORD_LIMIT for v in t)]
    if not good:
        raise NotAStroke("The stroke has no usable points.")
    if len(good) < len(triples):
        fixes.append(f"{len(triples) - len(good)} bad points dropped")
    if len(good) > MAX_INK_POINTS:
        # Evenly, keeping the first and the last point.
        step = (len(good) - 1) / (MAX_INK_POINTS - 1)
        fixes.append(f"points thinned from {len(good)} to {MAX_INK_POINTS}")
        good = [good[round(i * step)] for i in range(MAX_INK_POINTS)]
    return [v for t in good for v in t]


INK_HINTS = {
    "text": (InkTextRef, {"exact": 80, "prefix": 200, "suffix": 200}),
    "element": (InkElementRef, {"tag": 40, "path": 1000, "src": 2000}),
}


class NewInkMark(MarkInput):
    kind: Literal["ink"]
    quote: str = Field(default="", max_length=1000)  # the text the stroke is drawn on or by
    anchor: InkAnchor
    color: InkColor = "red"
    note: str = Field(default="", max_length=4000)

    @classmethod
    def repair(cls, data: dict[str, Any], fixes: list[str]) -> dict[str, Any]:
        # A stroke needs its points and its place in the document. The text and element
        # parts only help find that place again, so a bad one is dropped, not refused.
        _cut(data, "quote", 1000, fixes, "quote")
        anchor = data.get("anchor")
        if not isinstance(anchor, dict):
            raise NotAStroke("The stroke has no points and no place on the page.")
        anchor = data["anchor"] = dict(anchor)
        anchor["points"] = _usable_points(anchor.get("points"), fixes)
        doc = anchor.get("doc")
        if not (isinstance(doc, dict) and _number(doc.get("x")) and _number(doc.get("y"))):
            raise NotAStroke("The stroke has no place on the page.")
        doc = anchor["doc"] = dict(doc)
        if "vw" in doc and not (_number(doc["vw"]) and 0 <= doc["vw"] <= 100_000):
            doc.pop("vw")
            fixes.append("anchor.doc.vw dropped")
        width = anchor.get("width")
        if width is None:  # JavaScript sends NaN as null
            anchor["width"] = 2.5
            fixes.append("anchor.width set")
        elif _number(width) and not 0.5 <= width <= 40:
            anchor["width"] = min(max(width, 0.5), 40)
            fixes.append("anchor.width clamped")
        for name, (model, limits) in INK_HINTS.items():
            hint = anchor.get(name)
            if hint is None:
                continue
            if isinstance(hint, dict):
                hint = anchor[name] = dict(hint)
                for field, limit in limits.items():
                    _cut(hint, field, limit, fixes, f"anchor.{name}.{field}")
            try:
                model.model_validate(hint)
            except ValidationError as exc:
                anchor.pop(name)
                wrong = ", ".join(".".join(map(str, e["loc"])) or e["type"] for e in exc.errors())
                fixes.append(f"anchor.{name} dropped ({wrong})")
        return data


def _mark_kind(value: Any) -> str:
    kind = value.get("kind", "text") if isinstance(value, dict) else getattr(value, "kind", "text")
    return "ink" if kind == "ink" else "text"  # anything else fails as a text mark


NewMark = Annotated[
    Union[Annotated[NewPageMark, Tag("text")], Annotated[NewInkMark, Tag("ink")]],
    Discriminator(_mark_kind),
]


MAX_MAP_IDS = 3000  # store.MAX_MARKS


class MapBuild(MarkInput):
    """A press of "Mind map": what the open page knows that the server does not."""

    # The marks the page shows now, in page order.
    page_order: list[int] = Field(default_factory=list, max_length=MAX_MAP_IDS)
    # The headings above older marks, found on the open page: {"<mark id>": heading}.
    headings: dict[str, MarkHeading] = Field(default_factory=dict, max_length=MAX_MAP_IDS)

    @classmethod
    def repair(cls, data: dict[str, Any], fixes: list[str]) -> dict[str, Any]:
        order = data.get("page_order")
        if order is not None:
            if not isinstance(order, list):
                order = []
                fixes.append("page_order dropped")
            good = [i for i in order if isinstance(i, int) and not isinstance(i, bool) and 0 < i < 2**63]
            if len(good) < len(order):
                fixes.append(f"{len(order) - len(good)} page_order entries dropped")
            if len(good) > MAX_MAP_IDS:
                good = good[:MAX_MAP_IDS]
                fixes.append("page_order cut")
            data["page_order"] = good
        headings = data.get("headings")
        if headings is not None:
            if not isinstance(headings, dict):
                headings = {}
                fixes.append("headings dropped")
            good_headings: dict[str, Any] = {}
            for key, value in headings.items():
                if len(good_headings) >= MAX_MAP_IDS:
                    fixes.append("headings cut")
                    break
                if not (isinstance(key, str) and key.isdecimal() and len(key) <= 18):
                    fixes.append("headings entry dropped (id)")
                    continue
                heading = _repair_heading(value, fixes, "headings entry")
                if heading is not None:
                    good_headings[key] = heading
            data["headings"] = good_headings
        return data


class PageMarkChange(MarkInput):
    # Highlighter colours for text marks, pen colours for ink: the store checks which.
    color: Literal["yellow", "green", "blue", "pink", "red", "black"] | None = None
    note: str | None = Field(default=None, max_length=4000)


MARKS_PATH = re.compile(r"^/api/study/sessions/([^/]+)/marks(?:/[^/]+)?$")


def _mark_request(request: Request) -> str | None:
    """For a POST or PATCH on a session's marks: the session id's end, for the log."""
    match = MARKS_PATH.match(request.url.path)
    if match is None or request.method not in ("POST", "PATCH"):
        return None
    # The path is the client's: nothing in it may break the log line.
    return re.sub(r"[^\w-]", "?", match.group(1)[-6:])


def _kind_of(body: Any) -> str:
    kind = body.get("kind", "text") if isinstance(body, dict) else "?"
    return kind if kind in ("text", "ink") else "?"


class Mark(BaseModel):
    word: str = Field(max_length=200)
    mark: Literal["knew", "shaky", "forgot"]


class LessonMark(BaseModel):
    lesson: str = Field(max_length=60)
    mark: Literal["knew", "shaky", "forgot"]


class LessonDraw(BaseModel):
    lesson: str = Field(max_length=60)


class VoiceAsk(BaseModel):
    # An unknown kind is a 404 (checked in the route), not a malformed body.
    kind: str = Field(max_length=40)
    # A word's id (a number, or the number as text) or a lesson id.
    id: StrictInt | Annotated[str, Field(max_length=100)]


class PolishSettings(BaseModel):
    words_per_day: int | None = Field(default=None, ge=db.MIN_WORDS_PER_DAY, le=db.MAX_WORDS_PER_DAY)
    level: Literal["A1", "A2", "B1", "B2", "C1"] | None = None


class PolishRun(BaseModel):
    extra: int | None = Field(default=None, ge=1, le=db.MAX_WORDS_PER_DAY)


class StudySettings(BaseModel):
    model: Literal["claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5"] | None = None
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None


class Login(BaseModel):
    token: str = Field(max_length=500)


COOKIE = "companion_token"
# Browsers attach cookies to requests from other sites' forms too. A form cannot add a
# custom header, so requiring one on cookie-signed changes blocks that (CSRF).
CSRF_HEADER = "x-companion"
PAGE_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; media-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
SVG_CSP = "default-src 'none'; style-src 'unsafe-inline'"
STATIC_FILES = {
    "words.html": "text/html; charset=utf-8",
    "login.html": "text/html; charset=utf-8",
    "words.css": "text/css; charset=utf-8",
    "words.js": "text/javascript; charset=utf-8",
    "sound.js": "text/javascript; charset=utf-8",
    "grammar.js": "text/javascript; charset=utf-8",
    "login.js": "text/javascript; charset=utf-8",
    "icon.svg": "image/svg+xml",
}
# The study page for the iPad: its own files in static/, served at /study/<name>, the .html
# ones only through the /study and /study/copy.html routes. Add new page files here.
STUDY_CSP = (
    "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; "
    "style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
# PDF.js's worker: Chrome takes a dedicated worker's policy from its own response.
WORKER_CSP = "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'"
STUDY_FILES = {
    "study.html": "text/html; charset=utf-8",
    "study-copy.html": "text/html; charset=utf-8",
    "study.js": "text/javascript; charset=utf-8",
    "study.css": "text/css; charset=utf-8",
    "study-copy.js": "text/javascript; charset=utf-8",
    "study-copy.css": "text/css; charset=utf-8",
    "study-shim.js": "text/javascript; charset=utf-8",
}
# What the study page takes from the extension folder, served at /study/<same path> and
# never copied: the saved-copy viewer, the marks and the pen, and PDF.js. Nothing else in
# that folder is served.
JS = "text/javascript; charset=utf-8"
EXTENSION_FILES = {
    "copy.js": JS,
    "ink.js": JS,
    "marks.js": JS,
    "background.js": JS,
    "markdown.js": JS,
    "mindmap.js": JS,
    "copy.css": "text/css; charset=utf-8",
    "marks.css": "text/css; charset=utf-8",
    "icons/icon16.png": "image/png",
    "icons/icon128.png": "image/png",
    "vendor/pdfjs/pdf.min.mjs": JS,
    "vendor/pdfjs/pdf.worker.min.mjs": JS,
}
PDF_WORKER = "vendor/pdfjs/pdf.worker.min.mjs"
# Whole folders PDF.js fetches from by name: the folder, the names allowed, their types.
EXTENSION_DIRS = {
    "vendor/pdfjs/cmaps": (
        re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,80}\.bcmap"),
        {".bcmap": "application/octet-stream"},
    ),
    "vendor/pdfjs/standard_fonts": (
        re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,80}\.(?:pfb|ttf)"),
        {".pfb": "application/octet-stream", ".ttf": "font/ttf"},
    ),
}
PICTURE_NAME = re.compile(r"^[0-9]{1,10}\.svg$")
LESSON_PICTURE_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*\.svg$")


def static_file(name: str) -> bytes:
    return resources.files("companion").joinpath("static", name).read_bytes()


def extension_root(settings: Settings) -> Path | None:
    """The extension's folder: COMPANION_EXTENSION_DIR, or extension/ in this checkout.
    It counts only if it holds the extension's manifest."""
    folder = settings.extension_dir or Path(__file__).resolve().parents[2] / "extension"
    return folder if (folder / "manifest.json").is_file() else None


def extension_file(path: str) -> str | None:
    """For a path under /study/: the content type of the extension file there, or None
    when it is not one the study page may have. Only exact names, and names in the listed
    folders that fit their pattern, so "..", slashes and the like never get through."""
    if path in EXTENSION_FILES:
        return EXTENSION_FILES[path]
    folder, _, name = path.rpartition("/")
    listed = EXTENSION_DIRS.get(folder)
    if listed is None or not listed[0].fullmatch(name):
        return None
    return listed[1][name[name.rindex(".") :]]


def card_json(row: Any, voice_url: str | None = None, voice_clips: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": row["id"],
        "polish": row["polish"],
        "translation": row["translation"],
        "part_of_speech": row["part_of_speech"],
        "example_pl": row["example_pl"],
        "example_translation": row["example_translation"],
        "sound_alike": row["sound_alike"],
        "sound_alike_language": row["sound_alike_language"],
        "sound_parts": json.loads(row["sound_parts"]) if row["sound_parts"] else None,
        "scene": row["scene"],
        "story_language": row["story_language"],
        "image_url": f"/media/{row['image_path']}" if row["image_path"] else None,
        "image_alt": row["image_alt"] or "",
        "soundtrack": json.loads(row["image_sound"]) if row["image_sound"] else None,
        "added_on": row["added_on"],
        "due_on": row["due_on"],
        "last_mark": row["last_mark"],
        "box": row["box"],
        # The story's recording by the natural voice, when there is a fresh one, and where
        # the cartoon's keywords, the word and the story are in it (null: not cut; the
        # story then starts at 0).
        "voice_url": voice_url,
        "voice_clips": voice_clips if voice_url else None,
    }


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


TAILSCALE = ipaddress.ip_network("100.64.0.0/10")


def is_home_network(host: str) -> bool:
    """A private LAN address (192.168.x.x, 10.x.x.x, ...) or a Tailscale address."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if address.is_loopback or address.is_unspecified:
        return False
    return address.is_private or (address.version == 4 and address in TAILSCALE)


def exposed_address(settings: Settings) -> str:
    """The address other machines can reach. In Docker the container listens on 0.0.0.0
    and COMPANION_BIND says which host address the port is published on."""
    if settings.host in ("0.0.0.0", "::") and settings.bind:
        return settings.bind
    return settings.host


def check_exposure(settings: Settings) -> None:
    """Refuse to be reachable from other machines without an access token, unless the
    owner chose to allow that on the home network only."""
    if settings.access_token:
        return
    address = exposed_address(settings)
    if is_loopback(address):
        return
    if settings.open_on_home_network and is_home_network(address):
        return
    if settings.open_on_home_network:
        raise ValueError(
            f"The service would be reachable on {address}, which is not a home network or "
            "Tailscale address, so it needs COMPANION_ACCESS_TOKEN."
        )
    raise ValueError(
        f"The service would be reachable on {address}, but COMPANION_ACCESS_TOKEN is "
        "empty. Set a token, or set COMPANION_NO_TOKEN_ON_HOME_NETWORK=yes to allow "
        "devices on your home network without one."
    )


NO_MAP = object()


def _session_json(
    row: Any, messages: list[Any] | None = None, map_summary: Any = NO_MAP
) -> dict[str, Any]:
    data = {
        "id": row["id"],
        "title": row["title"],
        "url": row["url"],
        "status": row["status"],
        "error": row["error"],
        "depth": row["depth"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "copy": (
            {"kind": row["copy_kind"], "bytes": row["copy_bytes"], "saved_at": row["copy_at"]}
            if row["copy_kind"]
            else None
        ),
    }
    if map_summary is not NO_MAP:
        # The mind map made from the marks, if any: its status and how many marks are new.
        data["map"] = map_summary
    if messages is not None:
        data["messages"] = [
            {
                "id": m["id"],
                "role": m["role"],
                "kind": m["kind"],
                "content": m["content"],
                "model": m["model"],
                "effort": m["effort"],
            }
            for m in messages
        ]
    return data


def _mark_json(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "quote": row["quote"],
        "anchor": json.loads(row["anchor"] or "{}"),
        "color": row["color"],
        "note": row["note"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def create_app(
    settings: Settings,
    agent: StudyAgent | None = None,
    polish_jobs: PolishJobs | None = None,
    grammar_jobs: GrammarArtJobs | None = None,
    voice_jobs: voice.VoiceJobs | None = None,
) -> FastAPI:
    check_exposure(settings)
    extension = extension_root(settings)
    if extension is None:
        log.warning("The study page needs the extension folder (COMPANION_EXTENSION_DIR).")
    jobs = polish_jobs or PolishJobs(settings)
    lesson_art = grammar_jobs or GrammarArtJobs(settings)
    recorder = voice_jobs or voice.VoiceJobs(settings)
    # Today's words are recorded as soon as they exist, not when their story is opened.
    keeper = (
        voice.VoiceKeeper(settings, recorder, today=recorder.today)
        if settings.voice_ahead and voice.active(settings)
        else None
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        conn = db.connect(settings.db_path)
        store.fail_interrupted(conn)
        app.state.conn = conn
        app.state.study = StudyService(conn, settings, agent or SdkStudyAgent(settings))
        app.state.jobs = jobs
        app.state.lesson_art = lesson_art
        app.state.voice = recorder
        app.state.voice_keeper = keeper
        if keeper is not None:
            keeper.start()
        try:
            yield
        finally:
            if keeper is not None:
                keeper.stop()
        await app.state.study.wait_idle()
        conn.close()

    app = FastAPI(title="Study companion", version=__version__, lifespan=lifespan)
    # The grammar course is close to a megabyte of JSON; compressed it is a fifth of that.
    app.add_middleware(GZipMiddleware, minimum_size=20_000)

    # A refused mark used to leave no trace but a status code. Log where and why, never
    # the values: they are page text and the user's notes.
    @app.exception_handler(RequestValidationError)
    async def refused_input(request: Request, exc: RequestValidationError) -> Response:
        session = _mark_request(request)
        if session is not None:
            kind = _kind_of(exc.body) if request.method == "POST" else "change"
            wrong = "; ".join(
                f"{'.'.join(map(str, e.get('loc', ())))}: {e.get('type')} ({e.get('msg')})"
                for e in exc.errors()
            )
            log.warning("Mark refused, session ...%s, %s: %s", session, kind, wrong)
        try:
            return await request_validation_exception_handler(request, exc)
        except RecursionError:
            # The refused input is nested too deeply to be sent back: answer without it.
            errors = [{k: v for k, v in e.items() if k in ("type", "loc", "msg")} for e in exc.errors()]
            return JSONResponse({"detail": errors}, status_code=422)

    @app.exception_handler(NotAStroke)
    async def not_a_stroke(request: Request, exc: NotAStroke) -> Response:
        log.warning("Mark refused, session ...%s, ink: %s", _mark_request(request), exc)
        return JSONResponse({"detail": str(exc)}, status_code=422)

    def token_matches(supplied: str) -> bool:
        return hmac.compare_digest(supplied.encode(), settings.access_token.encode())

    def signed_in(request: Request) -> bool:
        if not settings.access_token:
            return True  # only possible when listening on this machine alone
        header = request.headers.get("authorization", "")
        if header.startswith("Bearer ") and token_matches(header[len("Bearer "):]):
            return True
        return token_matches(request.cookies.get(COOKIE, ""))

    def authorize(request: Request) -> None:
        if not signed_in(request):
            raise HTTPException(401, "Missing or wrong access token.")
        uses_header = request.headers.get("authorization", "").startswith("Bearer ")
        # Without a Bearer header, a change must carry the custom header. That stops other
        # web sites you visit from making your browser send changes here, token or not.
        if (
            not uses_header
            and request.method not in ("GET", "HEAD", "OPTIONS")
            and request.headers.get(CSRF_HEADER) != "1"
        ):
            raise HTTPException(403, "Missing X-Companion header.")

    def study(request: Request) -> StudyService:
        return request.app.state.study

    def session_or_404(service: StudyService, session_id: str) -> Any:
        row = store.get_session(service.conn, session_id)
        if row is None:
            raise HTTPException(404, "No such study session.")
        return row

    # ---------- pages ----------

    def page_headers(csp: str) -> dict[str, str]:
        return {
            "Content-Security-Policy": csp,
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-cache",
        }

    def page(name: str, csp: str = PAGE_CSP) -> Response:
        media_type = STATIC_FILES.get(name) or STUDY_FILES[name]
        return Response(static_file(name), media_type=media_type, headers=page_headers(csp))

    @app.get("/", include_in_schema=False)
    async def words_page(request: Request) -> Response:
        if not signed_in(request):
            return RedirectResponse("/login", status_code=303)
        return page("words.html")

    @app.get("/login", include_in_schema=False)
    async def login_page() -> Response:
        if not settings.access_token:
            return RedirectResponse("/", status_code=303)  # nothing to sign in to
        return page("login.html")

    @app.get("/static/{name}", include_in_schema=False)
    async def static(name: str) -> Response:
        if name not in STATIC_FILES or name.endswith(".html"):
            raise HTTPException(404)
        return page(name)

    # ---------- the study page, for a browser without the extension (the iPad) ----------

    @app.get("/study", include_in_schema=False)
    async def study_page(request: Request) -> Response:
        if not signed_in(request):
            return RedirectResponse("/login", status_code=303)
        return page("study.html", STUDY_CSP)

    @app.get("/study/copy.html", include_in_schema=False)
    async def study_copy_page(request: Request) -> Response:
        # This exact address: copy.js loads marks.js and ink.js from next to itself, and
        # background.js knows the viewer by it.
        if not signed_in(request):
            return RedirectResponse("/login", status_code=303)
        return page("study-copy.html", STUDY_CSP)

    @app.get("/study/{path:path}", include_in_schema=False)
    async def study_file(path: str, request: Request) -> Response:
        # No sign-in, as for /static: the code is not secret and holds no data.
        if path in STUDY_FILES and not path.endswith(".html"):
            return page(path, STUDY_CSP)
        media_type = extension_file(path)
        if media_type is None or extension is None:
            raise HTTPException(404)
        root = extension.resolve()
        file = (root / path).resolve()  # a symlink that leads out ends up outside root
        if not file.is_relative_to(root) or not file.is_file():
            raise HTTPException(404)
        headers = page_headers(WORKER_CSP if path == PDF_WORKER else STUDY_CSP)
        response = FileResponse(file, media_type=media_type, headers=headers, stat_result=file.stat())
        # Checked again on every use (no-cache): unchanged, it costs a 304; updated, the
        # new file comes through.
        etag = response.headers.get("etag")
        if etag and request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers | {"ETag": etag})
        return response

    @app.post("/api/login", include_in_schema=False)
    async def login(body: Login, request: Request) -> Response:
        if settings.access_token and not token_matches(body.token.strip()):
            raise HTTPException(401, "That is not the access token set on the mini PC.")
        response = Response(status_code=204)
        response.set_cookie(
            COOKIE,
            settings.access_token,
            max_age=365 * 24 * 3600,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return response

    @app.post("/api/logout", include_in_schema=False)
    async def logout() -> Response:
        response = Response(status_code=204)
        response.delete_cookie(COOKIE)
        return response

    @app.get("/media/{kind}/{name}", dependencies=[Depends(authorize)], include_in_schema=False)
    async def picture(kind: str, name: str) -> Response:
        if kind == "voice":
            return recording(name)
        # Word cartoons are named by card number, lesson cartoons by lesson id.
        pattern = {"polish": PICTURE_NAME, "grammar": LESSON_PICTURE_NAME}.get(kind)
        if pattern is None or len(name) > 60 or not pattern.match(name):
            raise HTTPException(404)
        path = art.images_dir(settings) / kind / name
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(
            path,
            media_type="image/svg+xml",
            headers={
                "Content-Security-Policy": SVG_CSP,
                "X-Content-Type-Options": "nosniff",
                # A word can be drawn again under the same name, so always check for a
                # newer file (a cheap 304 when nothing changed).
                "Cache-Control": "private, no-cache",
            },
        )

    def recording(name: str) -> Response:
        # A story's recording. Its name changes whenever its text or voice does, so the
        # browser may keep it for good.
        if len(name) > 120 or not voice.FILE_NAME.match(name):
            raise HTTPException(404)
        path = voice.voice_dir(settings) / name
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(
            path,
            media_type=voice.MIME[name.rsplit(".", 1)[1]],
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=31536000, immutable",
            },
        )

    # ---------- Polish words ----------

    @app.get("/api/polish/days", dependencies=[Depends(authorize)])
    async def polish_days(request: Request) -> list[dict[str, Any]]:
        rows = request.app.state.conn.execute(
            "SELECT added_on AS day, COUNT(*) AS words FROM words WHERE source = 'daily' "
            "GROUP BY added_on ORDER BY added_on DESC LIMIT 366"
        ).fetchall()
        return [{"day": r["day"], "words": r["words"]} for r in rows]

    @app.get("/api/polish/day/{day}", dependencies=[Depends(authorize)])
    async def polish_day(day: date, request: Request) -> dict[str, Any]:
        conn = request.app.state.conn
        iso = day.isoformat()
        before = conn.execute(
            "SELECT MAX(added_on) FROM words WHERE source = 'daily' AND added_on < ?", (iso,)
        ).fetchone()[0]
        after = conn.execute(
            "SELECT MIN(added_on) FROM words WHERE source = 'daily' AND added_on > ?", (iso,)
        ).fetchone()[0]
        return {
            "day": iso,
            "today": date.today().isoformat(),
            "previous": before,
            "next": after,
            "cards": cards_json(conn, db.cards_for_day(conn, day)),
        }

    @app.get("/api/polish/review", dependencies=[Depends(authorize)])
    async def polish_review(request: Request) -> list[dict[str, Any]]:
        conn = request.app.state.conn
        return cards_json(conn, review.due_words(conn, date.today()))

    def cards_json(conn: Any, rows: list[Any]) -> list[dict[str, Any]]:
        voices = voice.word_voices(conn, settings, rows)
        return [card_json(row, *voices.get(row["id"], (None, None))) for row in rows]

    @app.post("/api/polish/mark", dependencies=[Depends(authorize)])
    async def polish_mark(body: Mark, request: Request) -> dict[str, Any]:
        try:
            due = review.mark_word(request.app.state.conn, body.word, body.mark, date.today())
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"word": body.word, "mark": body.mark, "next_review": due.isoformat()}

    # ---------- grammar ----------

    @app.get("/api/grammar", dependencies=[Depends(authorize)])
    async def grammar_lessons(request: Request) -> dict[str, Any]:
        return {
            "language": content.LANGUAGE,
            "today": date.today().isoformat(),
            "sections": grammar.overview(
                request.app.state.conn, voice.lesson_voices(request.app.state.conn, settings)
            ),
        }

    @app.post("/api/grammar/mark", dependencies=[Depends(authorize)])
    async def grammar_mark(body: LessonMark, request: Request) -> dict[str, Any]:
        try:
            due = grammar.mark_lesson(request.app.state.conn, body.lesson, body.mark, date.today())
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"lesson": body.lesson, "mark": body.mark, "next_review": due.isoformat()}

    @app.get("/api/grammar/draw", dependencies=[Depends(authorize)])
    async def grammar_draw_status(request: Request) -> dict[str, Any]:
        return request.app.state.lesson_art.status()

    @app.post("/api/grammar/draw", status_code=202, dependencies=[Depends(authorize)])
    async def grammar_draw(body: LessonDraw, request: Request) -> dict[str, Any]:
        """Draw (or draw again) one lesson's cartoon in the background."""
        if grammar.find(body.lesson) is None:
            raise HTTPException(404, f"'{body.lesson}' is not a grammar lesson")
        if not settings.art:
            raise HTTPException(409, "Pictures are switched off (POLISH_ART=off).")
        if settings.polish_backend == "api":  # the plan bills nothing per request: no cap
            try:
                costs.check_budget(request.app.state.conn, date.today(), settings.daily_budget_usd)
            except costs.BudgetExceeded as exc:
                raise HTTPException(429, str(exc)) from exc
        if not request.app.state.lesson_art.start(body.lesson):
            raise HTTPException(409, "Another cartoon is being drawn. Try again in a minute.")
        return request.app.state.lesson_art.status()

    @app.get("/api/polish/settings", dependencies=[Depends(authorize)])
    async def polish_settings(request: Request) -> dict[str, Any]:
        return {
            "words_per_day": db.get_words_per_day(request.app.state.conn),
            "level": db.get_level(request.app.state.conn),
            "levels": [{"code": code, "description": text} for code, text in db.LEVELS.items()],
            "min": db.MIN_WORDS_PER_DAY,
            "max": db.MAX_WORDS_PER_DAY,
            "pictures": settings.art,
        }

    @app.put("/api/polish/settings", dependencies=[Depends(authorize)])
    async def save_polish_settings(body: PolishSettings, request: Request) -> dict[str, Any]:
        if body.words_per_day is not None:
            db.set_words_per_day(request.app.state.conn, body.words_per_day)
        if body.level is not None:
            db.set_level(request.app.state.conn, body.level)
        return await polish_settings(request)

    @app.get("/api/polish/run", dependencies=[Depends(authorize)])
    async def polish_run_status(request: Request) -> dict[str, Any]:
        return request.app.state.jobs.status()

    @app.post("/api/polish/run", status_code=202, dependencies=[Depends(authorize)])
    async def polish_run(body: PolishRun, request: Request) -> dict[str, Any]:
        conn = request.app.state.conn
        if settings.polish_backend == "api":  # the plan bills nothing per request: no cap
            try:
                costs.check_budget(conn, date.today(), settings.daily_budget_usd)
            except costs.BudgetExceeded as exc:
                raise HTTPException(429, str(exc)) from exc
        if not request.app.state.jobs.start(body.extra):
            raise HTTPException(409, "Already working on it.")
        return request.app.state.jobs.status()

    # ---------- the natural voice for the stories ----------

    def voice_answer(request: Request, kind: str, item_id: Any, start: bool) -> dict[str, Any]:
        try:
            return voice.page_state(
                request.app.state.conn, settings, request.app.state.voice, kind, item_id,
                date.today(), start=start,
            )
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/api/voice", dependencies=[Depends(authorize)])
    async def voice_status(
        request: Request,
        kind: Annotated[str, Query(max_length=40)],
        id: Annotated[str, Query(max_length=100)],
    ) -> dict[str, Any]:
        """The story's recording: never starts one."""
        return voice_answer(request, kind, id, start=False)

    @app.post("/api/voice", dependencies=[Depends(authorize)])
    async def voice_record(body: VoiceAsk, request: Request) -> dict[str, Any]:
        """The story's recording, queued if it has none. Always 200 for a known story:
        what went wrong at Google is in `state` and `message`, never a 5xx."""
        return voice_answer(request, body.kind, body.id, start=True)

    # ---------- shared ----------

    @app.get("/api/health", dependencies=[Depends(authorize)])
    async def health(request: Request) -> dict[str, Any]:
        conn = request.app.state.conn

        return {
            "ok": True,
            "version": __version__,
            "token_required": bool(settings.access_token),
            "spent_today_usd": round(costs.spent_on(conn, date.today()), 4),
            "daily_budget_usd": settings.daily_budget_usd,
        }

    @app.get("/api/study/settings", dependencies=[Depends(authorize)])
    async def study_settings(service: StudyService = Depends(study)) -> dict[str, Any]:
        model, effort = service.choice()
        return {
            "model": model,
            "effort": effort,
            "backend": settings.study_backend,
            "models": [{"id": k, "description": v} for k, v in db.STUDY_MODELS.items()],
            "efforts": [{"id": k, "description": v} for k, v in db.EFFORTS.items()],
        }

    @app.put("/api/study/settings", dependencies=[Depends(authorize)])
    async def save_study_settings(
        body: StudySettings, service: StudyService = Depends(study)
    ) -> dict[str, Any]:
        db.set_study_choice(service.conn, body.model, body.effort)
        return await study_settings(service)

    @app.get("/api/study/sessions", dependencies=[Depends(authorize)])
    async def list_sessions(service: StudyService = Depends(study)) -> list[dict[str, Any]]:
        return [_session_json(row) for row in store.list_sessions(service.conn)]

    @app.post("/api/study/sessions", status_code=202, dependencies=[Depends(authorize)])
    async def new_session(body: NewSession, service: StudyService = Depends(study)) -> dict[str, Any]:
        try:
            session_id = service.start_session(body.title, body.url, body.text)
        except SourceTooLong as exc:
            raise HTTPException(413, str(exc)) from exc
        except costs.BudgetExceeded as exc:
            raise HTTPException(429, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return _session_json(session_or_404(service, session_id), [], service.map_summary(session_id))

    @app.get("/api/study/sessions/{session_id}", dependencies=[Depends(authorize)])
    async def get_session(session_id: str, service: StudyService = Depends(study)) -> dict[str, Any]:
        row = session_or_404(service, session_id)
        return _session_json(
            row, store.messages(service.conn, session_id), service.map_summary(session_id)
        )

    @app.post(
        "/api/study/sessions/{session_id}/turns", status_code=202, dependencies=[Depends(authorize)]
    )
    async def new_turn(
        session_id: str, body: NewTurn, service: StudyService = Depends(study)
    ) -> dict[str, Any]:
        try:
            service.start_turn(session_id, body.kind, body.text, body.quote)
        except SessionNotFound as exc:
            raise HTTPException(404, "No such study session.") from exc
        except SessionBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        except costs.BudgetExceeded as exc:
            raise HTTPException(429, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        row = session_or_404(service, session_id)
        return _session_json(
            row, store.messages(service.conn, session_id), service.map_summary(session_id)
        )

    @app.delete(
        "/api/study/sessions/{session_id}", status_code=204, dependencies=[Depends(authorize)]
    )
    async def delete_session(session_id: str, service: StudyService = Depends(study)) -> None:
        row = session_or_404(service, session_id)
        if row["status"] == "working":
            raise HTTPException(409, "Still writing an answer. Try again when it is done.")
        store.delete_session(service.conn, session_id)  # its marks go with it
        shutil.rmtree(settings.study_dir / session_id, ignore_errors=True)
        (settings.copies_dir / f"{session_id}.pdf").unlink(missing_ok=True)

    # ---------- the saved copy of the studied page ----------
    # A PDF printed from your own tab when the session was made (so pages behind a login,
    # or changed or gone later, can still be read, marked and drawn on), or the PDF itself
    # when what you studied was a PDF. The extension shows it in its own viewer.

    @app.put("/api/study/sessions/{session_id}/copy", dependencies=[Depends(authorize)])
    async def save_copy(
        session_id: str,
        request: Request,
        kind: Literal["print", "pdf"] = "print",
        service: StudyService = Depends(study),
    ) -> dict[str, Any]:
        session_or_404(service, session_id)
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_COPY_BYTES:
            raise HTTPException(413, f"The copy is over {MAX_COPY_BYTES // 1_000_000} MB.")
        data = await request.body()
        if len(data) > MAX_COPY_BYTES:
            raise HTTPException(413, f"The copy is over {MAX_COPY_BYTES // 1_000_000} MB.")
        if not data.startswith(b"%PDF-"):
            raise HTTPException(422, "The copy is not a PDF.")
        settings.copies_dir.mkdir(parents=True, exist_ok=True)
        path = settings.copies_dir / f"{session_id}.pdf"
        partial = path.with_suffix(".part")
        partial.write_bytes(data)
        partial.replace(path)
        store.set_copy(service.conn, session_id, kind, len(data))
        return _session_json(session_or_404(service, session_id), None, service.map_summary(session_id))

    @app.get("/api/study/sessions/{session_id}/copy", dependencies=[Depends(authorize)])
    async def get_copy(session_id: str, service: StudyService = Depends(study)) -> FileResponse:
        row = session_or_404(service, session_id)
        path = settings.copies_dir / f"{session_id}.pdf"
        if not row["copy_kind"] or not path.exists():
            raise HTTPException(404, "This session has no saved copy.")
        return FileResponse(path, media_type="application/pdf", headers={"Cache-Control": "no-store"})

    # ---------- marks on the studied page ----------

    @app.get("/api/study/urls", dependencies=[Depends(authorize)])
    async def studied_urls(service: StudyService = Depends(study)) -> list[dict[str, Any]]:
        # The extension asks for the whole list now and then and looks pages up itself, so
        # the addresses you browse are never sent here one by one.
        return [{"id": row["id"], "url": row["url"]} for row in store.session_urls(service.conn)]

    def mark_or_404(service: StudyService, session_id: str, mark_id: int) -> Any:
        row = store.get_mark(service.conn, session_id, mark_id)
        if row is None:
            raise HTTPException(404, "No such mark.")
        return row

    @app.get("/api/study/sessions/{session_id}/marks", dependencies=[Depends(authorize)])
    async def list_marks(session_id: str, service: StudyService = Depends(study)) -> list[dict[str, Any]]:
        session_or_404(service, session_id)
        return [_mark_json(row) for row in store.marks(service.conn, session_id)]

    @app.post(
        "/api/study/sessions/{session_id}/marks", status_code=201, dependencies=[Depends(authorize)]
    )
    async def add_mark(
        session_id: str, body: NewMark, service: StudyService = Depends(study)
    ) -> dict[str, Any]:
        session_or_404(service, session_id)
        if body.fixes:
            fixes = "; ".join(body.fixes)
            log.warning("Mark repaired, session ...%s, %s: %s", session_id[-6:], body.kind, fixes)
        quote = " ".join(body.quote.split()) if body.kind == "ink" else body.quote.strip()
        if body.kind == "text" and not quote:
            log.warning("Mark refused, session ...%s, text: the quote is empty", session_id[-6:])
            raise HTTPException(422, "The marked text is empty.")
        if store.count_marks(service.conn, session_id) >= store.MAX_MARKS:
            raise HTTPException(422, f"This session already has {store.MAX_MARKS} marks.")
        mark_id = store.add_mark(
            service.conn, session_id, body.kind, quote, body.anchor.model_dump(exclude_none=True),
            body.color, body.note.strip(),
        )
        return _mark_json(mark_or_404(service, session_id, mark_id))

    @app.patch(
        "/api/study/sessions/{session_id}/marks/{mark_id}", dependencies=[Depends(authorize)]
    )
    async def change_mark(
        session_id: str, mark_id: int, body: PageMarkChange, service: StudyService = Depends(study)
    ) -> dict[str, Any]:
        session_or_404(service, session_id)
        if body.fixes:
            log.warning("Mark repaired, session ...%s, change: %s", session_id[-6:], "; ".join(body.fixes))
        note = body.note.strip() if body.note is not None else None
        try:
            changed = store.update_mark(service.conn, session_id, mark_id, note=note, color=body.color)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if not changed:
            raise HTTPException(404, "No such mark.")
        return _mark_json(mark_or_404(service, session_id, mark_id))

    # ---------- the mind map made from the marks ----------
    # He marks passages; the map is the headings above them and the passages, each named
    # by a keyword the model writes. Old maps drawn by the model from the conversation stay
    # messages of kind "mindmap" (the "mindmap" turn).

    @app.post(
        "/api/study/sessions/{session_id}/map", status_code=202, dependencies=[Depends(authorize)]
    )
    async def build_map(
        session_id: str, body: MapBuild | None = None, service: StudyService = Depends(study)
    ) -> dict[str, Any]:
        body = body or MapBuild()
        if body.fixes:
            log.warning("Map request repaired, session ...%s: %s", session_id[-6:], "; ".join(body.fixes))
        try:
            return service.build_map(
                session_id,
                body.page_order,
                {int(k): v.model_dump() for k, v in body.headings.items()},
            )
        except SessionNotFound as exc:
            raise HTTPException(404, "No such study session.") from exc
        except MapBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        except NoMarks as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/study/sessions/{session_id}/map", dependencies=[Depends(authorize)])
    async def get_map(session_id: str, service: StudyService = Depends(study)) -> dict[str, Any]:
        try:
            found = service.get_map(session_id)
        except SessionNotFound as exc:
            raise HTTPException(404, "No such study session.") from exc
        if found is None:
            raise HTTPException(404, "No mind map yet.")
        return found

    @app.delete(
        "/api/study/sessions/{session_id}/marks/{mark_id}",
        status_code=204,
        dependencies=[Depends(authorize)],
    )
    async def delete_mark(session_id: str, mark_id: int, service: StudyService = Depends(study)) -> None:
        session_or_404(service, session_id)
        if not store.delete_mark(service.conn, session_id, mark_id):
            raise HTTPException(404, "No such mark.")

    return app
