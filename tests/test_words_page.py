"""The words page and its API: sign-in, CSRF guard, days, marks, settings, jobs, pictures."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from companion import db
from companion.polish.jobs import PolishJobs
from companion.web import create_app

from conftest import FakeClient, card, response, text, tool_use
from test_art import GOOD_SVG

TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)
TOKEN = "s3cret-token"


class NoAgent:
    async def run_turn(self, *a, **k):  # the study companion is not used here
        raise AssertionError("not expected")


@pytest.fixture
def guarded(settings):
    return replace(settings, access_token=TOKEN)


@pytest.fixture
def seeded(guarded):
    conn = db.connect(guarded.db_path)
    db.add_card(conn, card("kot"), YESTERDAY)
    db.add_card(conn, card("pies"), TODAY)
    conn.close()
    return guarded


def make_client(settings, script=None):
    jobs = PolishJobs(settings, client_factory=lambda: FakeClient(script or []))
    return TestClient(create_app(settings, NoAgent(), polish_jobs=jobs), follow_redirects=False), jobs


def sign_in(client):
    assert client.post("/api/login", json={"token": TOKEN}, headers={"X-Companion": "1"}).status_code == 204


def test_signed_out_browser_is_sent_to_login(seeded):
    client, _ = make_client(seeded)
    with client:
        assert client.get("/").headers["location"] == "/login"
        login = client.get("/login")
        assert login.status_code == 200 and "Access token" in login.text
        assert "script-src 'self'" in login.headers["content-security-policy"]
        assert client.get("/api/polish/days").status_code == 401
        assert client.post("/api/login", json={"token": "wrong"}).status_code == 401


def test_cookie_sign_in_and_csrf_guard(seeded):
    client, _ = make_client(seeded)
    with client:
        sign_in(client)
        cookie = client.cookies.get("companion_token")
        assert cookie == TOKEN
        page = client.get("/")
        assert page.status_code == 200 and "Słówka" in page.text
        assert client.get("/static/words.js").status_code == 200
        assert client.get("/static/words.html").status_code == 404
        assert client.get("/static/../web.py").status_code == 404

        # A change signed only by the cookie needs the custom header (blocks other sites' forms).
        no_header = client.post("/api/polish/mark", json={"word": "kot", "mark": "knew"})
        assert no_header.status_code == 403
        ok = client.post("/api/polish/mark", json={"word": "kot", "mark": "knew"}, headers={"X-Companion": "1"})
        assert ok.status_code == 200

        # The extension's Bearer header needs no extra header.
        client.cookies.clear()
        bearer = {"Authorization": f"Bearer {TOKEN}"}
        assert client.put("/api/polish/settings", json={"words_per_day": 7}, headers=bearer).status_code == 200

        assert client.post("/api/logout", headers=bearer).status_code == 204


def test_days_cards_review_and_marks(seeded):
    client, _ = make_client(seeded)
    h = {"X-Companion": "1"}
    with client:
        sign_in(client)
        days = client.get("/api/polish/days").json()
        assert days == [{"day": TODAY.isoformat(), "words": 1}, {"day": YESTERDAY.isoformat(), "words": 1}]

        today = client.get(f"/api/polish/day/{TODAY}").json()
        assert today["previous"] == YESTERDAY.isoformat() and today["next"] is None
        assert [c["polish"] for c in today["cards"]] == ["pies"]
        first = today["cards"][0]
        assert first["sound_alike"] == "pies-ish" and first["image_url"] is None

        yesterday = client.get(f"/api/polish/day/{YESTERDAY}").json()
        assert yesterday["next"] == TODAY.isoformat() and yesterday["cards"][0]["polish"] == "kot"
        assert client.get("/api/polish/day/not-a-date").status_code == 422

        # Yesterday's card is due today.
        assert [c["polish"] for c in client.get("/api/polish/review").json()] == ["kot"]
        marked = client.post("/api/polish/mark", json={"word": "kot", "mark": "knew"}, headers=h).json()
        assert marked["next_review"] == (TODAY + timedelta(days=2)).isoformat()
        assert client.get("/api/polish/review").json() == []
        assert client.post("/api/polish/mark", json={"word": "nie", "mark": "knew"}, headers=h).status_code == 404
        assert client.post("/api/polish/mark", json={"word": "kot", "mark": "meh"}, headers=h).status_code == 422

        assert client.get("/api/polish/settings").json()["words_per_day"] == 5
        assert client.put("/api/polish/settings", json={"words_per_day": 8}, headers=h).json()["words_per_day"] == 8
        assert client.put("/api/polish/settings", json={"words_per_day": 21}, headers=h).status_code == 422
        assert client.get("/api/polish/settings").json()["level"] == "A2"
        changed = client.put("/api/polish/settings", json={"level": "B2"}, headers=h).json()
        assert changed["level"] == "B2" and changed["words_per_day"] == 8
        assert client.put("/api/polish/settings", json={"level": "Z9"}, headers=h).status_code == 422


def test_pictures_are_served_safely(seeded):
    folder = seeded.data_dir / "images" / "polish"
    folder.mkdir(parents=True)
    (folder / "1.svg").write_text(GOOD_SVG)
    client, _ = make_client(seeded)
    with client:
        assert client.get("/media/polish/1.svg").status_code == 401
        sign_in(client)
        picture = client.get("/media/polish/1.svg")
        assert picture.status_code == 200
        assert picture.headers["content-type"].startswith("image/svg+xml")
        assert picture.headers["content-security-policy"] == "default-src 'none'; style-src 'unsafe-inline'"
        for bad in ("2.svg", "x.svg", "..%2F..%2Fcompanion.db", "1.svg.bak"):
            assert client.get(f"/media/polish/{bad}").status_code == 404


def test_page_job_adds_words_then_draws_them(seeded):
    script = [
        response([tool_use("t1", card("dom"))]),
        response([text(json.dumps({"svg": GOOD_SVG, "alt": "A house."}))], stop_reason="end_turn"),
        response([text(json.dumps({"svg": GOOD_SVG, "alt": "A dog."}))], stop_reason="end_turn"),
        response([text(json.dumps({"svg": GOOD_SVG, "alt": "A cat."}))], stop_reason="end_turn"),
    ]
    client, jobs = make_client(seeded, script)
    h = {"X-Companion": "1"}
    with client:
        sign_in(client)
        started = client.post("/api/polish/run", json={"extra": 1}, headers=h)
        assert started.status_code == 202 and started.json()["state"] == "running"
        jobs.wait(10)
        status = client.get("/api/polish/run").json()
        assert status["state"] == "done", status
        assert status["message"] == "Added 1 word(s). Drew 3 picture(s)."  # incl. yesterday's
        cards = client.get(f"/api/polish/day/{TODAY}").json()["cards"]
        assert [c["polish"] for c in cards] == ["pies", "dom"]
        assert all(c["image_url"] for c in cards)
        assert client.get(cards[1]["image_url"]).status_code == 200


def test_page_job_draws_the_cards_saved_before_the_word_step_failed(seeded):
    picture = response([text(json.dumps({"svg": GOOD_SVG, "alt": "x"}))], stop_reason="end_turn")
    script = [response([tool_use("t1", card("dom"))]), response([], stop_reason="refusal"), picture, picture, picture]
    client, jobs = make_client(seeded, script)
    with client:
        sign_in(client)
        client.post("/api/polish/run", json={"extra": 2}, headers={"X-Companion": "1"})
        jobs.wait(10)
        status = client.get("/api/polish/run").json()
        assert status["state"] == "error" and "declined" in status["message"]
        assert "Drew 3 picture(s)" in status["message"]  # yesterday's kot, today's pies and dom
        cards = client.get(f"/api/polish/day/{TODAY}").json()["cards"]
        assert [(c["polish"], bool(c["image_url"])) for c in cards] == [("pies", True), ("dom", True)]


def test_page_job_reports_errors_and_one_at_a_time(seeded):
    client, jobs = make_client(replace(seeded, art=False), [response([], stop_reason="refusal")])
    h = {"X-Companion": "1"}
    with client:
        sign_in(client)
        client.post("/api/polish/run", json={"extra": 1}, headers=h)
        jobs.wait(10)
        status = client.get("/api/polish/run").json()
        assert status["state"] == "error" and "declined" in status["message"]
        assert client.post("/api/polish/run", json={"extra": 99}, headers=h).status_code == 422


def test_budget_blocks_the_page_job(seeded):
    client, _ = make_client(replace(seeded, daily_budget_usd=0.0001))
    with client:
        sign_in(client)
        conn = db.connect(seeded.db_path)
        from companion import costs

        costs.record_amount(conn, day=TODAY, job="x", model="m", cost_usd=1)
        blocked = client.post("/api/polish/run", json={}, headers={"X-Companion": "1"})
        assert blocked.status_code == 429 and "Daily budget" in blocked.json()["detail"]


def test_on_the_plan_the_page_job_is_not_capped(seeded, monkeypatch):
    from companion import costs
    from companion.polish import subscription

    def no_plan_here(*args, **kwargs):
        raise subscription.SubscriptionError("no Claude plan in the tests")

    monkeypatch.setattr(subscription, "ask", no_plan_here)
    client, jobs = make_client(replace(seeded, daily_budget_usd=0.0001, polish_backend="subscription"))
    with client:
        sign_in(client)
        conn = db.connect(seeded.db_path)
        costs.record_amount(conn, day=TODAY, job="x", model="m", cost_usd=1)
        started = client.post("/api/polish/run", json={}, headers={"X-Companion": "1"})
        assert started.status_code == 202  # API money over the cap does not block plan work
        jobs.wait(10)
        status = client.get("/api/polish/run").json()
        assert status["state"] == "error" and "no Claude plan in the tests" in status["message"]


def test_cards_carry_their_soundtrack_and_the_page_loads_the_synthesiser(seeded):
    conn = db.connect(seeded.db_path)
    track = {"ambience": "sea", "effects": [{"at": 1.0, "sound": "boing"}], "keywords_at": [1.8], "word_at": 4.5}
    conn.execute("UPDATE words SET image_path = 'polish/2.svg', image_sound = ? WHERE polish = 'pies'", (json.dumps(track),))
    conn.commit()
    client, _ = make_client(seeded)
    with client:
        sign_in(client)
        cards = {c["polish"]: c for c in client.get(f"/api/polish/day/{TODAY.isoformat()}").json()["cards"]}
        assert cards["pies"]["soundtrack"] == track
        assert cards["pies"]["sound_parts"] == [{"part": "pies", "keyword": "pies-ish"}]
        script = client.get("/static/sound.js")
        assert script.status_code == 200 and script.headers["content-type"].startswith("text/javascript")
        assert "SlowkaSound" in script.text
        page = client.get("/").text
        assert page.index("/static/sound.js") < page.index("/static/words.js")


def test_the_story_starts_hidden_behind_its_button(seeded):
    client, _ = make_client(seeded)
    with client:
        sign_in(client)
        page = client.get("/").text
        assert 'class="story-toggle"' in page and 'aria-expanded="false"' in page
        assert '<div class="story" hidden>' in page
        story = page.index('<div class="story" hidden>')
        assert story < page.index('class="scene"') and story < page.index('class="example"')
        cards = client.get(f"/api/polish/day/{TODAY.isoformat()}").json()["cards"]
        assert "story_language" in cards[0]
        script = client.get("/static/sound.js").text
        assert "readStory" in script
