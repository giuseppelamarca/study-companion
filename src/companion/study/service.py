"""Study sessions: starts agent turns in the background and records their outcome.

A turn can take a while, so the web API does not wait for it. It marks the session
'working', returns at once, and the side panel polls until the session is 'ready' (or
'error'). The work continues even if the panel is closed, and any computer that opens the
session later sees the result.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import date
from typing import Callable

from .. import costs, db
from ..config import Settings
from . import mindmap, prompts, store
from .agent import AgentError, StudyAgent

log = logging.getLogger(__name__)

JOB_NAME = "study"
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

    async def wait_idle(self) -> None:
        """Wait for all running turns (used at shutdown and in tests)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
