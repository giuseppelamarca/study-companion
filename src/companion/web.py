"""The HTTP API the browser extension talks to. Start it with `companion serve`."""

from __future__ import annotations

import hmac
import ipaddress
import shutil
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from . import __version__, costs, db
from .config import Settings
from .study import store
from .study.agent import SdkStudyAgent, StudyAgent
from .study.service import SessionBusy, SessionNotFound, SourceTooLong, StudyService


class NewSession(BaseModel):
    title: str = Field(default="", max_length=500)
    url: str = Field(default="", max_length=4000)
    # The real limit is checked in the service so the error can explain what to do.
    text: str = Field(max_length=5_000_000)


class NewTurn(BaseModel):
    kind: Literal["deeper", "question"]
    text: str = Field(default="", max_length=4000)
    quote: str = Field(default="", max_length=8000)


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_exposure(settings: Settings) -> None:
    """Refuse to listen beyond this machine without an access token."""
    if not settings.access_token and not is_loopback(settings.host):
        raise ValueError(
            f"COMPANION_HOST is {settings.host}, which other machines can reach, but "
            "COMPANION_ACCESS_TOKEN is empty. Set a token, or use 127.0.0.1."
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
    }
    if messages is not None:
        data["messages"] = [
            {"id": m["id"], "role": m["role"], "kind": m["kind"], "content": m["content"]}
            for m in messages
        ]
    return data


def create_app(settings: Settings, agent: StudyAgent | None = None) -> FastAPI:
    check_exposure(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        conn = db.connect(settings.db_path)
        store.fail_interrupted(conn)
        app.state.conn = conn
        app.state.study = StudyService(conn, settings, agent or SdkStudyAgent(settings))
        yield
        await app.state.study.wait_idle()
        conn.close()

    app = FastAPI(title="Study companion", version=__version__, lifespan=lifespan)

    def authorize(request: Request) -> None:
        if not settings.access_token:
            return  # only possible when listening on this machine alone
        supplied = request.headers.get("authorization", "")
        expected = f"Bearer {settings.access_token}"
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            raise HTTPException(401, "Missing or wrong access token.")

    def study(request: Request) -> StudyService:
        return request.app.state.study

    def session_or_404(service: StudyService, session_id: str) -> Any:
        row = store.get_session(service.conn, session_id)
        if row is None:
            raise HTTPException(404, "No such study session.")
        return row

    @app.get("/api/health", dependencies=[Depends(authorize)])
    async def health(request: Request) -> dict[str, Any]:
        conn = request.app.state.conn
        from datetime import date

        return {
            "ok": True,
            "version": __version__,
            "spent_today_usd": round(costs.spent_on(conn, date.today()), 4),
            "daily_budget_usd": settings.daily_budget_usd,
        }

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
        store.delete_session(service.conn, session_id)
        shutil.rmtree(settings.study_dir / session_id, ignore_errors=True)

    return app
