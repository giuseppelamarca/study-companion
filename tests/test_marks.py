"""Marks on a studied page: storage, the web API, and how they reach the study agent."""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from companion import db
from companion.study import prompts, store
from companion.web import create_app

from test_study import BROWSER, PAGE, FakeAgent, wait_ready

MARK = {
    "quote": "Plants make sugar.",
    "anchor": {"prefix": "Chapter one. ", "suffix": " They need light."},
    "color": "green",
}


@pytest.fixture
def agent():
    return FakeAgent()


@pytest.fixture
def client(settings, agent):
    with TestClient(create_app(settings, agent), headers=BROWSER) as test_client:
        yield test_client


@pytest.fixture
def session_id(client):
    created = client.post("/api/study/sessions", json=PAGE).json()["id"]
    wait_ready(client, created)
    return created


def marks_url(session_id, mark_id=None):
    base = f"/api/study/sessions/{session_id}/marks"
    return base if mark_id is None else f"{base}/{mark_id}"


# ---------- storage ----------


def test_store_keeps_kind_anchor_and_note_and_bumps_the_session(conn):
    session_id = store.create_session(conn, "T", "https://example.org/a", 10)
    conn.execute("UPDATE study_sessions SET updated_at = '2000-01-01T00:00:00+00:00'")
    mark_id = store.add_mark(conn, session_id, "text", "q", {"prefix": "p", "suffix": "s"}, "blue", "n")

    row = store.get_mark(conn, session_id, mark_id)
    assert (row["kind"], row["quote"], row["color"], row["note"]) == ("text", "q", "blue", "n")
    assert row["anchor"] == '{"prefix": "p", "suffix": "s"}'
    assert row["created_at"] == row["updated_at"]
    assert not store.get_session(conn, session_id)["updated_at"].startswith("2000")  # activity

    assert store.update_mark(conn, session_id, mark_id, note="new", color="pink")
    row = store.get_mark(conn, session_id, mark_id)
    assert (row["note"], row["color"]) == ("new", "pink")
    assert not store.update_mark(conn, session_id, 999, note="x")
    with pytest.raises(ValueError):
        store.update_mark(conn, session_id, mark_id, color="purple")
    with pytest.raises(ValueError):
        store.add_mark(conn, session_id, "pen", "", {}, "blue")
    with pytest.raises(ValueError):
        store.add_mark(conn, session_id, "ink", "", {}, "yellow")  # a highlighter colour
    ink_id = store.add_mark(conn, session_id, "ink", "", {"points": []}, "red")
    with pytest.raises(ValueError):
        store.update_mark(conn, session_id, ink_id, color="pink")
    store.delete_mark(conn, session_id, ink_id)

    assert store.delete_mark(conn, session_id, mark_id)
    assert not store.delete_mark(conn, session_id, mark_id)
    assert store.marks(conn, session_id) == []


def test_marks_belong_to_their_session_and_go_with_it(conn):
    first = store.create_session(conn, "A", "https://example.org/a", 10)
    second = store.create_session(conn, "B", "https://example.org/b", 10)
    one = store.add_mark(conn, first, "text", "one", {}, "yellow")
    store.add_mark(conn, first, "text", "two", {}, "yellow")
    store.add_mark(conn, second, "text", "other", {}, "yellow")

    assert [m["quote"] for m in store.marks(conn, first)] == ["one", "two"]
    assert store.get_mark(conn, second, one) is None  # not through another session
    assert not store.delete_mark(conn, second, one)

    store.delete_session(conn, first)
    left = conn.execute("SELECT session_id, quote FROM study_marks").fetchall()
    assert [(r["session_id"], r["quote"]) for r in left] == [(second, "other")]


def test_an_existing_database_gets_the_marks_table(tmp_path):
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
    store.add_mark(conn, "s1", "text", "kept", {"prefix": "", "suffix": ""}, "yellow")
    assert [m["quote"] for m in store.marks(conn, "s1")] == ["kept"]
    conn.close()


# ---------- web API ----------


def test_add_list_change_and_delete_a_mark(client, session_id):
    added = client.post(marks_url(session_id), json=MARK | {"quote": "  Plants make sugar.  "})
    assert added.status_code == 201
    mark = added.json()
    assert mark["kind"] == "text" and mark["quote"] == "Plants make sugar."
    assert mark["anchor"] == MARK["anchor"] and mark["color"] == "green" and mark["note"] == ""

    second = client.post(marks_url(session_id), json={"quote": "light"}).json()
    assert (second["color"], second["anchor"]) == ("yellow", {"prefix": "", "suffix": ""})
    assert [m["id"] for m in client.get(marks_url(session_id)).json()] == [mark["id"], second["id"]]

    changed = client.patch(marks_url(session_id, mark["id"]), json={"note": " Key idea ", "color": "pink"})
    assert changed.status_code == 200
    assert (changed.json()["note"], changed.json()["color"]) == ("Key idea", "pink")
    only_note = client.patch(marks_url(session_id, mark["id"]), json={"note": ""}).json()
    assert (only_note["note"], only_note["color"]) == ("", "pink")

    assert client.delete(marks_url(session_id, mark["id"])).status_code == 204
    assert client.delete(marks_url(session_id, mark["id"])).status_code == 404
    assert [m["id"] for m in client.get(marks_url(session_id)).json()] == [second["id"]]


def test_mark_input_checks(client, session_id):
    assert client.post(marks_url(session_id), json={"quote": "   "}).status_code == 422
    assert client.post(marks_url(session_id), json={"quote": "x" * 5001}).status_code == 422
    assert client.post(marks_url(session_id), json={"quote": "a", "color": "purple"}).status_code == 422
    assert client.post(marks_url(session_id), json={"quote": "a", "kind": "ink"}).status_code == 422
    long_anchor = {"quote": "a", "anchor": {"prefix": "p" * 201}}
    assert client.post(marks_url(session_id), json=long_anchor).status_code == 422

    mark_id = client.post(marks_url(session_id), json={"quote": "a"}).json()["id"]
    assert client.patch(marks_url(session_id, mark_id), json={"color": "red"}).status_code == 422
    assert client.patch(marks_url(session_id, mark_id), json={"note": "n" * 4001}).status_code == 422
    assert client.patch(marks_url(session_id, 9999), json={"note": "x"}).status_code == 404
    assert client.patch(marks_url(session_id, "abc"), json={"note": "x"}).status_code == 422

    assert client.get(marks_url("nope")).status_code == 404
    assert client.post(marks_url("nope"), json={"quote": "a"}).status_code == 404
    assert client.patch(marks_url("nope", mark_id), json={"note": "x"}).status_code == 404
    assert client.delete(marks_url("nope", mark_id)).status_code == 404


INK = {
    "kind": "ink",
    "quote": "  tiny   pores ",
    "color": "blue",
    "anchor": {
        "width": 3,
        "points": [0, 0, 0.5, 10.5, 2, 0.6, 20, 4, 0.7],
        "text": {"exact": "pores", "prefix": "tiny ", "suffix": " called", "at": 2,
                 "dx": -4, "dy": 12.5, "h": 18},
        "doc": {"x": 120, "y": 340, "vw": 1280},
    },
}


def test_ink_strokes_are_marks_of_their_own_kind(client, session_id):
    added = client.post(marks_url(session_id), json=INK)
    assert added.status_code == 201, added.text
    stroke = added.json()
    assert (stroke["kind"], stroke["quote"], stroke["color"]) == ("ink", "tiny pores", "blue")
    assert stroke["anchor"]["points"] == INK["anchor"]["points"]
    assert stroke["anchor"]["surface"] == "page" and "element" not in stroke["anchor"]
    assert stroke["anchor"]["text"]["exact"] == "pores" and stroke["anchor"]["doc"]["y"] == 340

    on_image = INK | {"quote": "", "anchor": INK["anchor"] | {
        "text": None, "element": {"tag": "img", "src": "https://example.org/a.png", "index": 2,
                                  "path": "main > figure:nth-of-type(1) > img", "dx": 5, "dy": 6, "w": 640}}}
    image_stroke = client.post(marks_url(session_id), json=on_image)
    assert image_stroke.status_code == 201, image_stroke.text
    assert image_stroke.json()["quote"] == "" and "text" not in image_stroke.json()["anchor"]

    kinds = [(m["kind"], m["id"]) for m in client.get(marks_url(session_id)).json()]
    assert kinds == [("ink", stroke["id"]), ("ink", image_stroke.json()["id"])]
    assert client.patch(marks_url(session_id, stroke["id"]), json={"color": "black"}).json()["color"] == "black"
    assert client.patch(marks_url(session_id, stroke["id"]), json={"color": "yellow"}).status_code == 422
    assert client.delete(marks_url(session_id, stroke["id"])).status_code == 204


def test_ink_input_checks(client, session_id):
    def refused(change):
        return client.post(marks_url(session_id), json=INK | change).status_code == 422

    anchor = INK["anchor"]
    assert refused({"color": "yellow"})  # a highlighter colour
    assert refused({"anchor": anchor | {"points": [0, 0]}})  # not whole points
    assert refused({"anchor": anchor | {"points": [0, 0, 0.5, 1]}})
    assert refused({"anchor": anchor | {"points": [0, 0, 0.5] * 2001}})
    assert refused({"anchor": anchor | {"width": 0}})
    assert refused({"anchor": {k: v for k, v in anchor.items() if k != "doc"}})
    assert refused({"anchor": anchor | {"surface": "elsewhere"}})
    assert refused({"anchor": anchor | {"text": anchor["text"] | {"h": 0}}})
    assert refused({"anchor": anchor | {"text": anchor["text"] | {"exact": ""}}})
    assert refused({"quote": "q" * 1001})
    assert refused({"kind": "pen"})
    assert refused({"anchor": anchor | {"points": [None, 0, 0.5]}})  # NaN, as JSON.stringify sends it
    assert refused({"anchor": anchor | {"points": [1e7, 0, 0.5]}})
    assert client.get(marks_url(session_id)).json() == []
    # A stroke near no text is fine: only the document position.
    bare = INK | {"quote": "", "anchor": {"width": 2, "points": [1, 1, 0.5], "doc": {"x": 5, "y": 5}}}
    assert client.post(marks_url(session_id), json=bare).status_code == 201


def test_a_mark_cannot_be_reached_through_another_session(client, session_id):
    other = client.post("/api/study/sessions", json=PAGE | {"url": "https://example.org/b"}).json()["id"]
    wait_ready(client, other)
    mark_id = client.post(marks_url(session_id), json={"quote": "mine"}).json()["id"]
    assert client.patch(marks_url(other, mark_id), json={"note": "x"}).status_code == 404
    assert client.delete(marks_url(other, mark_id)).status_code == 404
    assert client.get(marks_url(other)).json() == []


def test_too_many_marks_are_refused(client, session_id, settings, monkeypatch):
    monkeypatch.setattr(store, "MAX_MARKS", 2)
    assert client.post(marks_url(session_id), json={"quote": "a"}).status_code == 201
    assert client.post(marks_url(session_id), json={"quote": "b"}).status_code == 201
    refused = client.post(marks_url(session_id), json={"quote": "c"})
    assert refused.status_code == 422 and "2 marks" in refused.json()["detail"]


def test_deleting_the_session_deletes_its_marks(client, session_id, settings):
    client.post(marks_url(session_id), json=MARK)
    assert client.delete(f"/api/study/sessions/{session_id}").status_code == 204
    assert client.get(marks_url(session_id)).status_code == 404
    conn = db.connect(settings.db_path)
    assert conn.execute("SELECT COUNT(*) FROM study_marks").fetchone()[0] == 0


def test_marks_can_be_made_while_an_answer_is_being_written(client, agent, session_id):
    agent.hold = asyncio.Event()
    client.post(f"/api/study/sessions/{session_id}/turns", json={"kind": "deeper"})
    assert client.post(marks_url(session_id), json={"quote": "a"}).status_code == 201
    client.portal.call(agent.hold.set)
    wait_ready(client, session_id)


def test_studied_urls_lists_every_session_newest_first(client, session_id, settings):
    other = client.post("/api/study/sessions", json=PAGE | {"url": "https://example.org/b"}).json()["id"]
    wait_ready(client, other)
    assert client.get("/api/study/urls").json()[0] == {"id": other, "url": "https://example.org/b"}
    conn = db.connect(settings.db_path)  # times have one-second steps: make both older
    conn.execute("UPDATE study_sessions SET updated_at = '2026-01-01T00:00:00+00:00'")
    conn.commit()
    client.post(marks_url(session_id), json={"quote": "a"})  # marking makes it the most recent
    assert client.get("/api/study/urls").json() == [
        {"id": session_id, "url": PAGE["url"]},
        {"id": other, "url": "https://example.org/b"},
    ]


def test_marks_need_the_same_sign_in_as_the_rest(settings, agent):
    guarded = replace(settings, access_token="s3cret")
    with TestClient(create_app(guarded, agent), headers=BROWSER) as client:
        assert client.get("/api/study/urls").status_code == 401
        assert client.get(marks_url("x")).status_code == 401
        assert client.post(marks_url("x"), json={"quote": "a"}).status_code == 401
        assert client.patch(marks_url("x", 1), json={"note": "a"}).status_code == 401
        assert client.delete(marks_url("x", 1)).status_code == 401
    with TestClient(create_app(settings, agent)) as client:  # no X-Companion header
        session_id = client.post("/api/study/sessions", json=PAGE, headers=BROWSER).json()["id"]
        wait_ready(client, session_id)
        assert client.post(marks_url(session_id), json={"quote": "a"}).status_code == 403
        assert client.get(marks_url(session_id)).status_code == 200


# ---------- what the agent is sent ----------


def test_marks_and_notes_go_with_deeper_questions_and_mind_maps(client, agent, session_id):
    first = client.post(marks_url(session_id), json=MARK).json()
    client.patch(marks_url(session_id, first["id"]), json={"note": "Why sugar  and\nnot fat?"})
    client.post(marks_url(session_id), json={"quote": "Light   is\n energy."})

    expected = (
        '<marks>\n- "Plants make sugar."\n  My note: Why sugar and not fat?\n'
        '- "Light is energy."\n</marks>'
    )
    for body in ({"kind": "deeper"}, {"kind": "question", "text": "Why?"}, {"kind": "mindmap"}):
        client.post(f"/api/study/sessions/{session_id}/turns", json=body)
        wait_ready(client, session_id)
        assert agent.calls[-1]["prompt"].endswith(expected), body
        assert "I marked these passages" in agent.calls[-1]["prompt"]

    # A new screen is new material: no marks with it. The shown message stays as typed.
    client.post(
        f"/api/study/sessions/{session_id}/turns", json={"kind": "add", "text": "Screen two.", "quote": "Two"}
    )
    session = wait_ready(client, session_id)
    assert "<marks>" not in agent.calls[-1]["prompt"]
    assert all("<marks>" not in m["content"] for m in session["messages"])


def test_no_marks_no_marks_section(client, agent, session_id):
    client.post(f"/api/study/sessions/{session_id}/turns", json={"kind": "deeper"})
    wait_ready(client, session_id)
    assert "<marks>" not in agent.calls[-1]["prompt"]


def test_marks_section_is_kept_to_a_size(monkeypatch):
    long = prompts.marks_section([{"kind": "text", "quote": "y" * 5000, "note": ""}])
    assert "y" * prompts.MAX_MARK_QUOTE_CHARS + "…\"" in long
    monkeypatch.setattr(prompts, "MAX_MARKS_CHARS", 60)
    marks = [
        {"kind": "text", "quote": "first passage", "note": ""},
        {"kind": "text", "quote": "x" * 5000, "note": ""},
        {"kind": "text", "quote": "   ", "note": "empty quote is skipped"},
        {"kind": "ink", "quote": "", "note": "a drawing, not text"},
        {"kind": "text", "quote": "last one", "note": None},
    ]
    section = prompts.marks_section(marks)
    assert '- "first passage"' in section and '- "last one"' in section
    assert "x" * 100 not in section and "(1 more marks left out for length.)" in section
    assert "drawing" not in section and "empty quote" not in section
    assert prompts.marks_section([]) == ""


def test_ink_reaches_the_agent_once_per_passage():
    marks = [
        {"kind": "text", "quote": "Plants make sugar", "note": ""},
        {"kind": "ink", "quote": "tiny pores", "note": ""},
        {"kind": "ink", "quote": "tiny  pores", "note": ""},  # the next stroke of the same word
        {"kind": "ink", "quote": "tiny pores", "note": "ask about this"},
        {"kind": "ink", "quote": "", "note": ""},  # drawn far from any text
    ]
    section = prompts.marks_section(marks)
    assert section.count('Pen drawing on or next to: "tiny pores"') == 2
    assert "My note: ask about this" in section
    assert "not the drawing itself" in section
    assert "not the drawing itself" not in prompts.marks_section(marks[:1])
