"""The saved copy of a studied page: a PDF kept with the session on the mini PC."""

from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from companion import db, web
from companion.web import create_app

from test_marks import INK, marks_url
from test_study import BROWSER, PAGE, FakeAgent, wait_ready

PDF = b"%PDF-1.4\n1 0 obj << >> endobj\ntrailer << >>\n%%EOF\n"


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings, FakeAgent()), headers=BROWSER) as test_client:
        yield test_client


@pytest.fixture
def session_id(client):
    created = client.post("/api/study/sessions", json=PAGE).json()["id"]
    wait_ready(client, created)
    return created


def copy_url(session_id):
    return f"/api/study/sessions/{session_id}/copy"


def put(client, session_id, data=PDF, **params):
    return client.put(copy_url(session_id), content=data, params=params,
                      headers={"Content-Type": "application/pdf"})


def test_save_and_read_a_copy(client, session_id, settings):
    assert client.get(f"/api/study/sessions/{session_id}").json()["copy"] is None
    assert client.get(copy_url(session_id)).status_code == 404

    saved = put(client, session_id)
    assert saved.status_code == 200, saved.text
    copy = saved.json()["copy"]
    assert (copy["kind"], copy["bytes"]) == ("print", len(PDF)) and copy["saved_at"]

    got = client.get(copy_url(session_id))
    assert got.status_code == 200 and got.content == PDF
    assert got.headers["content-type"] == "application/pdf"
    assert (settings.copies_dir / f"{session_id}.pdf").read_bytes() == PDF
    listed = client.get("/api/study/sessions").json()
    assert next(s for s in listed if s["id"] == session_id)["copy"]["bytes"] == len(PDF)

    # Saving again replaces it; a studied PDF is kept as kind "pdf".
    again = put(client, session_id, PDF + b"%more\n", kind="pdf").json()["copy"]
    assert (again["kind"], again["bytes"]) == ("pdf", len(PDF) + 6)
    assert client.get(copy_url(session_id)).content == PDF + b"%more\n"
    assert not list(settings.copies_dir.glob("*.part"))


def test_copy_input_checks(client, session_id, monkeypatch):
    assert put(client, session_id, b"<html>not a pdf</html>").status_code == 422
    assert put(client, session_id, kind="mhtml").status_code == 422
    assert put(client, "nope").status_code == 404
    assert client.get(copy_url("nope")).status_code == 404
    monkeypatch.setattr(web, "MAX_COPY_BYTES", 20)
    too_big = put(client, session_id)
    assert too_big.status_code == 413 and "MB" in too_big.json()["detail"]
    assert client.get(f"/api/study/sessions/{session_id}").json()["copy"] is None


def test_deleting_the_session_deletes_its_copy(client, session_id, settings):
    put(client, session_id)
    path = settings.copies_dir / f"{session_id}.pdf"
    assert path.exists()
    assert client.delete(f"/api/study/sessions/{session_id}").status_code == 204
    assert not path.exists()


def test_ink_on_the_copy_is_kept_apart_from_the_page(client, session_id):
    on_copy = INK | {"anchor": INK["anchor"] | {"surface": "copy", "text": None,
                     "element": {"tag": "div", "path": "#page-2", "dx": 10, "dy": 20, "w": 612}}}
    saved = client.post(marks_url(session_id), json=on_copy)
    assert saved.status_code == 201, saved.text
    assert saved.json()["anchor"]["surface"] == "copy"
    assert saved.json()["anchor"]["element"]["path"] == "#page-2"


def test_copy_needs_the_token(client, settings, session_id):
    guarded = replace(settings, access_token="s3cret")
    with TestClient(create_app(guarded, FakeAgent()), headers=BROWSER) as other:
        assert other.get(copy_url(session_id)).status_code == 401
        assert put(other, session_id).status_code == 401


def test_an_old_database_gains_the_copy_columns(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE study_sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL,"
        " source_chars INTEGER NOT NULL, status TEXT NOT NULL, error TEXT, sdk_session_id TEXT,"
        " depth INTEGER NOT NULL DEFAULT 0, sdk_cost_usd REAL NOT NULL DEFAULT 0,"
        " created_at TEXT NOT NULL, updated_at TEXT NOT NULL);"
        "INSERT INTO study_sessions VALUES ('s1', 'Old', 'https://example.org', 5, 'ready', NULL,"
        " NULL, 0, 0, '2026-12-01', '2026-12-01');"
    )
    old.commit()
    old.close()
    conn = db.connect(path)
    row = conn.execute("SELECT copy_kind, copy_bytes, copy_at FROM study_sessions").fetchone()
    assert tuple(row) == (None, None, None)
    conn.close()
