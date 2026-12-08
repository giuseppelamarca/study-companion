"""Study sessions: starts agent turns in the background and records their outcome.

A turn can take a while, so the web API does not wait for it. It marks the session
'working', returns at once, and the side panel polls until the session is 'ready' (or
'error'). The work continues even if the panel is closed, and any computer that opens the
session later sees the result.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from datetime import date, datetime, timezone
from typing import Any, Callable, Iterable, Mapping

from .. import costs, db
from ..config import Settings
from . import markmap, mindmap, prompts, store
from .agent import AgentError, StudyAgent

log = logging.getLogger(__name__)

JOB_NAME = "study"
MAP_JOB_NAME = "study-map"
KINDS = ("deeper", "question", "add", "mindmap")
# Requests that carry the reader's marks (an added screen is new material, not a question).
WITH_MARKS = ("deeper", "question", "mindmap")
MAX_QUESTION_CHARS = 4000


class SessionNotFound(LookupError):
    pass


class SessionBusy(RuntimeError):
    """The session is still writing its previous answer."""


class SourceTooLong(ValueError):
    pass


class MapBusy(RuntimeError):
    """The map's keywords are still being written."""


class NoMarks(ValueError):
    """The session has no marked passages to make a map from."""


MAP_BUDGET = "Daily budget reached: new keywords are first words for now."
MAP_RETRY = " Keywords not written; press Update map to try again."
MAP_PARTLY = "Some keywords are first words for now: press Update map to try again."
MAP_SLOW = "The keywords took too long to write." + MAP_RETRY
# Seconds one keyword request may take. A request that hangs would otherwise leave the map
# "building", and every press refused, until the service restarts.
MAP_LABEL_TIMEOUT = 300.0


class StudyService:
    def __init__(
        self,
        conn: sqlite3.Connection,
        settings: Settings,
        agent: StudyAgent,
        today: Callable[[], date] = date.today,
    ) -> None:
        self.conn = conn
        self.settings = settings
        self.agent = agent
        self.today = today
        self._tasks: set[asyncio.Task[None]] = set()
        self.map_label_timeout = MAP_LABEL_TIMEOUT

    # --- starting work -------------------------------------------------------

    def _check_budget(self) -> None:
        """The money cap, only when turns are billed to the API key (not on the Claude plan)."""
        if self.settings.study_backend == "api":
            costs.check_budget(self.conn, self.today(), self.settings.daily_budget_usd)

    def start_session(self, title: str, url: str, text: str) -> str:
        """Create a session for a page and start writing its overview."""
        text = text.strip()
        if not text:
            raise ValueError("The page has no readable text.")
        if len(text) > prompts.MAX_SOURCE_CHARS:
            raise SourceTooLong(
                f"The page is too long ({len(text):,} characters; the limit is "
                f"{prompts.MAX_SOURCE_CHARS:,}). Select the part you want to study and try again."
            )
        self._check_budget()

        title = title.strip() or url
        session_id = store.create_session(self.conn, title, url, len(text))
        workdir = self.settings.study_dir / session_id
        workdir.mkdir(parents=True, exist_ok=True)
        # Kept on disk next to the session; a later phase lets the agent read it as a file.
        (workdir / "source.txt").write_text(text, encoding="utf-8")

        prompt = prompts.overview_prompt(title, url, text, self.settings.study_language)
        self._spawn(session_id, prompt, "overview")
        return session_id

    def start_turn(self, session_id: str, kind: str, text: str = "", quote: str = "") -> None:
        """Ask for more detail, or ask a question, in an existing session."""
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        session = store.get_session(self.conn, session_id)
        if session is None:
            raise SessionNotFound(session_id)
        if session["status"] == "working":
            raise SessionBusy("Still writing the previous answer.")
        text, quote = text.strip(), quote.strip()
        if kind == "question" and not text:
            raise ValueError("The question is empty.")
        if kind == "question" and len(text) > MAX_QUESTION_CHARS:
            raise ValueError(f"The question is too long (over {MAX_QUESTION_CHARS} characters).")
        if kind == "add":
            if not text:
                raise ValueError("This screen has no readable text.")
            if len(text) > prompts.MAX_SOURCE_CHARS:
                raise SourceTooLong(
                    f"This screen is too long ({len(text):,} characters). Select the part you "
                    "want and ask about it instead."
                )
        self._check_budget()

        if kind == "deeper":
            level = session["depth"] + 1
            prompt = prompts.deeper_prompt(level, text)
            shown = "More detail" + (f": {text}" if text else "")
            store.update_session(self.conn, session_id, status="working", error=None, depth=level)
        elif kind == "mindmap":
            updating = any(
                m["role"] == "assistant" and m["kind"] == "mindmap"
                for m in store.messages(self.conn, session_id)
            )
            prompt = mindmap.prompt(updating)
            shown = "Update the mind map" if updating else "Mind map"
            store.update_session(self.conn, session_id, status="working", error=None)
        elif kind == "add":
            title = quote or "Next part"
            prompt = prompts.add_part_prompt(title, session["url"], text)
            shown = f"Added: {title} ({len(text):,} characters)"
            source = self.settings.study_dir / session_id / "source.txt"
            with source.open("a", encoding="utf-8") as handle:
                handle.write(f"\n\n----- {title} -----\n\n{text}")
            store.update_session(self.conn, session_id, status="working", error=None)
        else:
            prompt = prompts.question_prompt(text, quote)
            shown = (f"> {quote}\n\n" if quote else "") + text
            store.update_session(self.conn, session_id, status="working", error=None)
        if kind in WITH_MARKS:
            # Both backends get the same prompt text, so this is all it takes for either.
            prompt += prompts.marks_section(store.marks(self.conn, session_id))
        store.add_message(self.conn, session_id, "user", kind, shown)
        self._spawn(session_id, prompt, kind)

    # --- the background turn -------------------------------------------------

    def _spawn(self, session_id: str, prompt: str, kind: str) -> None:
        task = asyncio.create_task(self._run(session_id, prompt, kind))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def choice(self) -> tuple[str, str]:
        return db.get_study_choice(self.conn, self.settings.study_model, self.settings.study_effort)

    async def _run(self, session_id: str, prompt: str, kind: str) -> None:
        session = store.get_session(self.conn, session_id)
        model, effort = self.choice()
        try:
            result = await self.agent.run_turn(
                prompt,
                workdir=self.settings.study_dir / session_id,
                resume=session["sdk_session_id"],
                model=model,
                effort=effort,
            )
        except AgentError as exc:
            store.update_session(self.conn, session_id, status="error", error=str(exc))
            return
        except Exception:  # noqa: BLE001 - a background task must always leave a final status
            log.exception("Study turn crashed")
            store.update_session(
                self.conn, session_id, status="error", error="Something went wrong on the server."
            )
            return
        if store.get_session(self.conn, session_id) is None:
            return  # deleted while the answer was being written

        # The SDK reports a running total per session, so this turn cost the difference.
        total = result.session_cost_usd or 0.0
        before = session["sdk_cost_usd"]
        turn_cost = total - before if total >= before else total
        costs.record_amount(
            self.conn,
            day=self.today(),
            job=JOB_NAME,
            model=costs.plan_model(result.model) if getattr(result, "plan", False) else result.model,
            cost_usd=turn_cost,
            input_tokens=int(result.usage.get("input_tokens") or 0),
            output_tokens=int(result.usage.get("output_tokens") or 0),
            cache_read_tokens=int(result.usage.get("cache_read_input_tokens") or 0),
            cache_write_tokens=int(result.usage.get("cache_creation_input_tokens") or 0),
        )
        content, error = result.text, None
        if kind == "mindmap":
            try:
                content = mindmap.parse(result.text)
            except mindmap.MindMapError as exc:
                log.warning("Unusable mind map: %s", exc)
                content, error = None, "Could not build the mind map this time. Try again."
        if content is not None:
            store.add_message(
                self.conn, session_id, "assistant", kind, content, model=result.model, effort=effort
            )
        store.update_session(
            self.conn,
            session_id,
            status="error" if error else "ready",
            error=error,
            sdk_session_id=result.sdk_session_id,
            sdk_cost_usd=max(total, before),
        )

    # --- the mind map made from the marks ------------------------------------
    # He decides what goes on the map by marking passages; the model only writes the
    # keywords, in a short request of its own that neither joins the conversation nor
    # makes the session busy. Everything else is decided here, from the marks alone.

    def _map_marks(self, session_id: str) -> list[sqlite3.Row]:
        """The marks a map is made of: marked text, not pen strokes."""
        return [
            m for m in store.marks(self.conn, session_id)
            if m["kind"] == "text" and m["quote"].strip()
        ]

    @staticmethod
    def _map_data(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        try:
            data = json.loads(row["data"])
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def build_map(
        self,
        session_id: str,
        page_order: Iterable[int] = (),
        headings: Mapping[int, Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Make the session's map, or bring it up to date with the marks. What can be decided
        at once is saved and returned at once; new keywords follow in the background.
        Nothing here waits, so two presses in a row cannot both start one."""
        session = store.get_session(self.conn, session_id)
        if session is None:
            raise SessionNotFound(session_id)
        row = store.get_map(self.conn, session_id)
        if row is not None and row["status"] == "building":
            raise MapBusy("Still writing the keywords of the map.")
        for mark_id, heading in (headings or {}).items():
            store.set_mark_heading(self.conn, session_id, int(mark_id), dict(heading), commit=False)
        self.conn.commit()  # once, not once per mark
        marks = self._map_marks(session_id)
        if not marks:
            raise NoMarks("Mark some passages first: the map is made from your marks.")

        built_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        data, pending = markmap.plan(self._map_data(row), marks, list(page_order), built_at)
        status, error = "ready", None
        if pending and self.settings.study_map_labels == "ai":
            try:
                self._check_budget()
            except costs.BudgetExceeded:
                error = MAP_BUDGET
            else:
                status = "building"
        store.save_map(self.conn, session_id, data, status, error)
        if status == "building":
            task = asyncio.create_task(self._label_map(session_id, markmap.batches(pending)))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return markmap.assemble(data, marks, session["title"], status, error)

    async def _label_map(self, session_id: str, batches: list[list[tuple[str, Any]]]) -> None:
        error: str | None = None
        try:
            error = await self._write_labels(session_id, batches)
        except AgentError as exc:
            error = str(exc) + MAP_RETRY
        except asyncio.TimeoutError:
            log.warning("Mind map keywords: no answer after %.0f s", self.map_label_timeout)
            error = MAP_SLOW
        except Exception:  # noqa: BLE001 - a background task must always leave a final status
            log.exception("Mind map keywords crashed")
            error = "Something went wrong on the server." + MAP_RETRY
        # Always ends ready: the map is usable with first words where keywords are missing.
        if store.get_session(self.conn, session_id) is None:
            return  # deleted meanwhile, with its map
        data = self._map_data(store.get_map(self.conn, session_id))
        if data is not None:
            store.save_map(self.conn, session_id, data, "ready", error)

    async def _write_labels(
        self, session_id: str, batches: list[list[tuple[str, Any]]]
    ) -> str | None:
        """Ask for the keywords batch by batch, saving each batch's as soon as it comes.
        Returns the error to show, if any."""
        model = self.settings.study_map_model or self.choice()[0]
        effort = self.settings.study_map_effort
        missing = False
        for batch in batches:
            data = self._map_data(store.get_map(self.conn, session_id))
            if data is None:
                return None
            # Marks may be added or deleted while the keywords are written.
            prompt, id_map = markmap.label_prompt(batch, data, self._map_marks(session_id))
            if not id_map:
                continue
            try:
                self._check_budget()
            except costs.BudgetExceeded:
                return MAP_BUDGET
            result = await asyncio.wait_for(
                self.agent.label(prompt, schema=markmap.LABEL_SCHEMA, model=model, effort=effort),
                self.map_label_timeout,
            )
            if store.get_session(self.conn, session_id) is None:
                return None
            usage = result.usage or {}
            costs.record_amount(
                self.conn,
                day=self.today(),
                job=MAP_JOB_NAME,
                model=costs.plan_model(result.model) if result.plan else result.model,
                cost_usd=result.cost_usd,
                input_tokens=int(usage.get("input_tokens") or 0),
                output_tokens=int(usage.get("output_tokens") or 0),
                cache_read_tokens=int(usage.get("cache_read_input_tokens") or 0),
                cache_write_tokens=int(usage.get("cache_creation_input_tokens") or 0),
            )
            current = self._map_data(store.get_map(self.conn, session_id))
            if current is None:
                return None
            labelled, done = markmap.apply_labels(current, result.data, id_map)
            if len(done) < len(id_map):
                log.warning("Mind map keywords: %d of %d unusable", len(id_map) - len(done), len(id_map))
                missing = True
            store.save_map(self.conn, session_id, labelled, "building")
        return MAP_PARTLY if missing else None

    def get_map(self, session_id: str) -> dict[str, Any] | None:
        """The session's map as it stands, with the marks' text, notes and colours of now."""
        session = store.get_session(self.conn, session_id)
        if session is None:
            raise SessionNotFound(session_id)
        row = store.get_map(self.conn, session_id)
        data = self._map_data(row)
        if row is None or data is None:
            return None
        return markmap.assemble(
            data, self._map_marks(session_id), session["title"], row["status"], row["error"]
        )

    def map_summary(self, session_id: str) -> dict[str, Any] | None:
        """For the session's JSON: enough to label the button without fetching the map."""
        row = store.get_map(self.conn, session_id)
        data = self._map_data(row)
        if row is None or data is None:
            return None
        return {
            "status": row["status"],
            "built_at": data.get("built_at") or "",
            "new_marks": markmap.new_marks(data, self._map_marks(session_id)),
        }

    async def wait_idle(self) -> None:
        """Wait for all running turns (used at shutdown and in tests)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
