"""The mini PC's web service. Start it with `companion serve`.

- /            the Polish words page, for any browser on the home network or Tailscale
- /api/polish  what that page uses
- /api/study   what the study companion extension uses

Two ways to sign in, both with COMPANION_ACCESS_TOKEN: the extension sends it as a Bearer
header; a browser signs in once at /login and then carries it in a cookie.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import re
import shutil
from contextlib import asynccontextmanager
from datetime import date
from importlib import resources
from typing import Annotated, Any, Literal, Union

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel, Discriminator, Field, Tag, field_validator

from . import __version__, costs, db
from .config import Settings
from .polish import art, content, grammar, review
from .polish.jobs import GrammarArtJobs, PolishJobs
from .study import store
from .study.agent import SdkStudyAgent, StudyAgent
from .study.service import SessionBusy, SessionNotFound, SourceTooLong, StudyService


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


class TextAnchor(BaseModel):
    """Where a text mark sits: the page text just before and just after the quote."""

    prefix: str = Field(default="", max_length=200)
    suffix: str = Field(default="", max_length=200)


class NewPageMark(BaseModel):
    kind: Literal["text"] = "text"
    quote: str = Field(max_length=5000)
    anchor: TextAnchor = Field(default_factory=TextAnchor)
    color: MarkColor = "yellow"
    note: str = Field(default="", max_length=4000)


# Ink: one pen stroke per mark. Its points are relative to an origin, and the anchors say
# where that origin goes on a later visit: next to a character of the page text (so the
# stroke follows the text when the page reflows), at a picture or other element (so it
# follows the element), or, failing both, at the same place in the document.
InkColor = Literal["red", "blue", "green", "black"]
Coord = Annotated[float, Field(allow_inf_nan=False, ge=-1_000_000, le=1_000_000)]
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

    x: Coord
    y: Coord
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


class NewInkMark(BaseModel):
    kind: Literal["ink"]
    quote: str = Field(default="", max_length=1000)  # the text the stroke is drawn on or by
    anchor: InkAnchor
    color: InkColor = "red"
    note: str = Field(default="", max_length=4000)


def _mark_kind(value: Any) -> str:
    kind = value.get("kind", "text") if isinstance(value, dict) else getattr(value, "kind", "text")
    return "ink" if kind == "ink" else "text"  # anything else fails as a text mark


NewMark = Annotated[
    Union[Annotated[NewPageMark, Tag("text")], Annotated[NewInkMark, Tag("ink")]],
    Discriminator(_mark_kind),
]


class PageMarkChange(BaseModel):
    # Highlighter colours for text marks, pen colours for ink: the store checks which.
    color: Literal["yellow", "green", "blue", "pink", "red", "black"] | None = None
    note: str | None = Field(default=None, max_length=4000)


class Mark(BaseModel):
    word: str = Field(max_length=200)
    mark: Literal["knew", "shaky", "forgot"]


class LessonMark(BaseModel):
    lesson: str = Field(max_length=60)
    mark: Literal["knew", "shaky", "forgot"]


class LessonDraw(BaseModel):
    lesson: str = Field(max_length=60)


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
    "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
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
PICTURE_NAME = re.compile(r"^[0-9]{1,10}\.svg$")
LESSON_PICTURE_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*\.svg$")


def static_file(name: str) -> bytes:
    return resources.files("companion").joinpath("static", name).read_bytes()


def card_json(row: Any) -> dict[str, Any]:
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


def _session_json(row: Any, messages: list[Any] | None = None) -> dict[str, Any]:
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
) -> FastAPI:
    check_exposure(settings)
    jobs = polish_jobs or PolishJobs(settings)
    lesson_art = grammar_jobs or GrammarArtJobs(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        conn = db.connect(settings.db_path)
        store.fail_interrupted(conn)
        app.state.conn = conn
        app.state.study = StudyService(conn, settings, agent or SdkStudyAgent(settings))
        app.state.jobs = jobs
        app.state.lesson_art = lesson_art
        yield
        await app.state.study.wait_idle()
        conn.close()

    app = FastAPI(title="Study companion", version=__version__, lifespan=lifespan)
    # The grammar course is close to a megabyte of JSON; compressed it is a fifth of that.
    app.add_middleware(GZipMiddleware, minimum_size=20_000)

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

    def page(name: str) -> Response:
        return Response(
            static_file(name),
            media_type=STATIC_FILES[name],
            headers={
                "Content-Security-Policy": PAGE_CSP,
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-cache",
            },
        )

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
            "cards": [card_json(row) for row in db.cards_for_day(conn, day)],
        }

    @app.get("/api/polish/review", dependencies=[Depends(authorize)])
    async def polish_review(request: Request) -> list[dict[str, Any]]:
        return [card_json(row) for row in review.due_words(request.app.state.conn, date.today())]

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
            "sections": grammar.overview(request.app.state.conn),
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
        return _session_json(session_or_404(service, session_id), [])

    @app.get("/api/study/sessions/{session_id}", dependencies=[Depends(authorize)])
    async def get_session(session_id: str, service: StudyService = Depends(study)) -> dict[str, Any]:
        row = session_or_404(service, session_id)
        return _session_json(row, store.messages(service.conn, session_id))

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
        return _session_json(row, store.messages(service.conn, session_id))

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
        return _session_json(session_or_404(service, session_id))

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
        quote = " ".join(body.quote.split()) if body.kind == "ink" else body.quote.strip()
        if body.kind == "text" and not quote:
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
        note = body.note.strip() if body.note is not None else None
        try:
            changed = store.update_mark(service.conn, session_id, mark_id, note=note, color=body.color)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if not changed:
            raise HTTPException(404, "No such mark.")
        return _mark_json(mark_or_404(service, session_id, mark_id))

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
