"""Run the Polish job from the web page: new words, then their pictures, in the background.

The job uses the synchronous Anthropic client, so it runs in a worker thread with its own
database connection, and the page polls `status()` until it is done. Only one job runs at
a time; the daily timer and the page share the same budget cap.
"""

from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timezone
from typing import Any, Callable

from .. import costs, db
from ..config import Settings
from . import art, grammar, pipeline, subscription

log = logging.getLogger(__name__)


def default_client() -> Any:
    import anthropic

    return anthropic.Anthropic()


def describe_error(exc: Exception) -> str:
    """A sentence for the page, for errors from our code or from the Anthropic SDK."""
    if isinstance(exc, (costs.BudgetExceeded, pipeline.PipelineError, subscription.SubscriptionError)):
        return str(exc)
    name = type(exc).__name__
    if name == "AuthenticationError":
        return "The API key was rejected. Check ANTHROPIC_API_KEY on the mini PC."
    if name == "RateLimitError":
        return "The API is rate limiting requests. Try again in a minute."
    if name == "APIConnectionError":
        return "The mini PC could not reach the API. Check its network."
    if name in ("APIStatusError", "BadRequestError", "InternalServerError", "PermissionDeniedError"):
        return f"The API returned an error: {getattr(exc, 'message', exc)}"
    return "Something went wrong on the server. See the service log."


class PolishJobs:
    def __init__(
        self,
        settings: Settings,
        client_factory: Callable[[], Any] = default_client,
        today: Callable[[], date] = date.today,
    ) -> None:
        self.settings = settings
        self.client_factory = client_factory
        self.today = today
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status: dict[str, Any] = {"state": "idle", "message": "", "finished_at": None}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def start(self, extra: int | None, draw: bool = True) -> bool:
        """Start a job. False if one is already running."""
        with self._lock:
            if self._status["state"] == "running":
                return False
            self._status = {"state": "running", "message": "Choosing words…", "finished_at": None}
            self._thread = threading.Thread(target=self._run, args=(extra, draw), daemon=True)
            self._thread.start()
            return True

    def _set(self, **fields: Any) -> None:
        with self._lock:
            self._status.update(fields)

    def _run(self, extra: int | None, draw: bool) -> None:
        conn = db.connect(self.settings.db_path)
        today = self.today()
        try:
            # The Messages API client is needed only with POLISH_BACKEND=api; the plan path
            # starts Claude Code for each request instead.
            client = self.client_factory() if self.settings.polish_backend == "api" else None
            words_error: pipeline.PipelineError | None = None
            try:
                result = pipeline.run_daily(conn, client, self.settings, today, extra=extra)
                message = (
                    "Today's words were already there."
                    if result.skipped
                    else f"Added {len(result.saved)} word(s)."
                )
            except pipeline.PipelineError as exc:
                # Cards are saved one by one, so some may be there: still draw them.
                words_error = exc
                message = str(exc)
            if draw and self.settings.art:
                self._set(message=message + " Drawing the pictures…")
                pictures = art.draw_missing(conn, client, self.settings, today)
                if pictures.drawn:
                    message += f" Drew {len(pictures.drawn)} picture(s)."
                if pictures.failed:
                    message += f" {len(pictures.failed)} picture(s) failed; they are retried next time."
            self._set(state="error" if words_error else "done", message=message)
        except Exception as exc:  # noqa: BLE001 - the page must always learn how it ended
            if not isinstance(
                exc, (costs.BudgetExceeded, pipeline.PipelineError, subscription.SubscriptionError)
            ):
                log.exception("Polish job failed")
            self._set(state="error", message=describe_error(exc))
        finally:
            self._set(finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            conn.close()

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)


class GrammarArtJobs:
    """Draw one grammar lesson's cartoon when the page asks for it, one at a time."""

    def __init__(
        self,
        settings: Settings,
        client_factory: Callable[[], Any] = default_client,
        today: Callable[[], date] = date.today,
    ) -> None:
        self.settings = settings
        self.client_factory = client_factory
        self.today = today
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status: dict[str, Any] = {"state": "idle", "lesson": None, "message": ""}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def start(self, lesson_id: str) -> bool:
        """Start drawing. False if a cartoon is already being drawn."""
        with self._lock:
            if self._status["state"] == "running":
                return False
            self._status = {"state": "running", "lesson": lesson_id, "message": "Drawing the cartoon…"}
            self._thread = threading.Thread(target=self._run, args=(lesson_id,), daemon=True)
            self._thread.start()
            return True

    def _run(self, lesson_id: str) -> None:
        conn = db.connect(self.settings.db_path)
        try:
            client = self.client_factory() if self.settings.polish_backend == "api" else None
            result = grammar.draw_lessons(conn, client, self.settings, self.today(), only=[lesson_id])
            if result.drawn:
                state, message = "done", "The cartoon is ready."
            else:
                state, message = "error", result.failed.get(lesson_id, "No cartoon was drawn.")
        except Exception as exc:  # noqa: BLE001 - the page must always learn how it ended
            if not isinstance(exc, (costs.BudgetExceeded, subscription.SubscriptionError)):
                log.exception("Grammar cartoon failed")
            state, message = "error", describe_error(exc)
        finally:
            conn.close()
        with self._lock:
            self._status = {"state": state, "lesson": lesson_id, "message": message}

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
