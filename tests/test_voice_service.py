"""Recordings of the stories: the service, the queue, the page's API, the media route,
the daily run and the command line. Google and Claude are scripted stand-ins."""

from __future__ import annotations

import argparse
import copy
import json
import sqlite3
import threading
import urllib.request
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from companion import cli, costs, db
from companion.polish import content, subscription
from companion.voice import director, gemini, script, service
from companion.web import create_app

from conftest import FakeClient, card, response, text
from test_grammar import SECTIONS
from test_subscription import ScriptedAsk
from test_voice_gemini import MARKER, FakeGoogle, audio_answer, documented_error, wav

TODAY = date.today()
TOKEN = "s3cret-token"


class NoAgent:
    async def run_turn(self, *a, **k):
        raise AssertionError("not expected")


@pytest.fixture
def course(monkeypatch):
    monkeypatch.setattr(content, "load_grammar", lambda *a, **k: copy.deepcopy(SECTIONS))


@pytest.fixture
def voiced(settings, monkeypatch, course):
    """The voice active: a key, a prebuilt voice (no lookup) and the plain script."""
    monkeypatch.setenv("GEMINI_API_KEY", MARKER)
    return replace(settings, voice_name="Kore", voice_script="plain", access_token=TOKEN)


def seed(settings, *words, day=TODAY):
    conn = db.connect(settings.db_path)
    for w in words:
        db.add_card(conn, card(w, scene=f"Un {w.upper()} enorme balla sul tavolo!"), day)
    ids = {w: db.get_word(conn, w)["id"] for w in words}
    conn.close()
    return ids


def open_db(settings):
    return db.connect(settings.db_path)


# ---------- the service ----------


def test_a_recording_is_saved_with_its_row_and_replayed(voiced):
    ids = seed(voiced, "kot")
    conn = open_db(voiced)
    item = service.load_item(conn, "word", ids["kot"])
    assert item.story == "Un KOT enorme balla sul tavolo!" and item.keywords == ["kot-ish"]
    fake = FakeGoogle((200, audio_answer(wav(2.0))))

    done = service.record(conn, voiced, item, TODAY, opener=fake)

    assert done.seconds == 2.0 and done.script_by == "plain" and done.path.read_bytes()[:4] == b"RIFF"
    assert done.path.parent == voiced.data_dir / "media" / "voice"
    assert service.FILE_NAME.match(done.path.name) and done.path.name.startswith(f"word-{ids['kot']}-")
    sent = fake.requests[0]["body"]["input"][0]["content"]
    # The cartoon's keyword and the Polish word first, then the story (one request a card).
    assert [c["text"] for c in sent] == [
        "kot-ish. <long pause>", "kot. <long pause>",
        "Un KOT enorme balla sul tavolo!", "<short pause> To jest kot.", "<short pause> This is a kot-en.",
    ]
    assert "mime_type" not in fake.requests[0]["body"]["response_format"]  # always WAV
    assert done.tags == 2
    row = service.get_track(conn, "word", str(ids["kot"]))
    assert row["state"] == "ready" and row["mime"] == "audio/wav" and row["voice"] == "Kore"
    assert [s["style"] for s in json.loads(row["script"])[:3]] == [
        script.KEYWORD_STYLE, script.POLISH_STYLE, script.PLAIN_STYLE,
    ]
    # A silent stand-in cannot be cut: the recording is kept, without clips.
    assert done.keywords == 1 and done.clips is None and row["clips"] is None
    assert service.word_urls(conn, voiced, db.cards_for_day(conn, TODAY)) == {ids["kot"]: done.url}
    assert service.made_on(conn, TODAY) == 1
    # No temporary file is left behind.
    assert [p.name for p in done.path.parent.iterdir()] == [done.path.name]
    conn.close()


def test_a_rewritten_story_is_stale_and_its_old_file_goes_once_the_new_one_is_saved(voiced):
    ids = seed(voiced, "kot")
    conn = open_db(voiced)
    first = service.record(conn, voiced, service.load_item(conn, "word", ids["kot"]), TODAY,
                           opener=FakeGoogle((200, audio_answer())))
    db.update_card(conn, ids["kot"], card("kot", scene="Un KOT minuscolo dorme!"))
    assert service.word_urls(conn, voiced, db.cards_for_day(conn, TODAY)) == {}
    assert [i.item_id for i in service.waiting(conn, voiced, kind="word")] == [str(ids["kot"])]
    # A failed new attempt keeps the old file.
    with pytest.raises(gemini.VoiceBlocked):
        service.record(conn, voiced, service.load_item(conn, "word", ids["kot"]), TODAY,
                       opener=FakeGoogle((400, documented_error("safety"))))
    assert first.path.is_file()
    second = service.record(conn, voiced, service.load_item(conn, "word", ids["kot"]), TODAY,
                            opener=FakeGoogle((200, audio_answer())))
    assert second.path != first.path and second.path.is_file() and not first.path.exists()
    conn.close()


def test_a_new_voice_makes_recordings_stale(voiced):
    ids = seed(voiced, "kot")
    conn = open_db(voiced)
    service.record(conn, voiced, service.load_item(conn, "word", ids["kot"]), TODAY,
                   opener=FakeGoogle((200, audio_answer())))
    other = replace(voiced, voice_name="Puck")
    assert service.word_urls(conn, other, db.cards_for_day(conn, TODAY)) == {}
    assert service.word_urls(conn, voiced, db.cards_for_day(conn, TODAY)) != {}
    conn.close()


def test_our_daily_cap_and_googles_daily_limit_are_respected(voiced):
    ids = seed(voiced, "kot", "pies")
    conn = open_db(voiced)
    capped = replace(voiced, voice_max_per_day=1)
    service.record(conn, capped, service.load_item(conn, "word", ids["kot"]), TODAY,
                   opener=FakeGoogle((200, audio_answer())))
    with pytest.raises(gemini.VoiceDailyLimit, match="VOICE_MAX_PER_DAY"):
        service.record(conn, capped, service.load_item(conn, "word", ids["pies"]), TODAY, opener=FakeGoogle())
    # Tomorrow the count starts again.
    assert service.limit_message(conn, capped, TODAY + timedelta(days=1)) is None

    with pytest.raises(gemini.VoiceDailyLimit):
        service.record(conn, voiced, service.load_item(conn, "word", ids["pies"]), TODAY,
                       opener=FakeGoogle((429, documented_error("quota_exceeded"))))
    # Remembered until Google's day starts again: nothing more is even tried.
    with pytest.raises(gemini.VoiceDailyLimit, match="Google.*starts again in about"):
        service.record(conn, voiced, service.load_item(conn, "word", ids["pies"]), TODAY, opener=FakeGoogle())
    assert service.limit_message(conn, voiced, TODAY, now=service.clock() + timedelta(days=2)) is None
    conn.close()


def test_without_a_key_or_with_voice_off_nothing_is_offered(settings, monkeypatch, course):
    ids = seed(settings, "kot")
    conn = open_db(settings)
    assert not service.active(settings)
    with pytest.raises(gemini.VoiceOff):
        service.record(conn, settings, service.load_item(conn, "word", ids["kot"]), TODAY, opener=FakeGoogle())
    monkeypatch.setenv("GEMINI_API_KEY", MARKER)
    assert service.active(settings) and not service.active(replace(settings, voice=False))
    conn.close()


def test_claude_writes_the_script_on_the_plan_and_a_bad_one_falls_back(voiced, monkeypatch):
    monkeypatch.setenv(subscription.TOKEN_ENV, "test-token")
    ai = replace(voiced, voice_script="ai", polish_backend="subscription", learner_note="SECRET NOTE")
    ids = seed(ai, "kot", "pies")
    conn = open_db(ai)
    good = {"segments": [
        {"text": "Un <short pause> KOT enorme", "style": "solemn documentary voice"},
        {"text": "<gasp> balla sul tavolo! <laugh>", "style": "breathless panic"},
    ]}
    fake = ScriptedAsk(good, {"segments": [{"text": "Un PIES piccolo balla!", "style": "x"}]})
    monkeypatch.setattr(subscription, "ask", fake)

    done = service.record(conn, ai, service.load_item(conn, "word", ids["kot"]), TODAY,
                          opener=FakeGoogle((200, audio_answer())))
    assert done.script_by == "ai" and done.tags == 5
    prompt = fake.calls[0]["prompt"]
    assert "Un KOT enorme balla sul tavolo!" in prompt and "kot-ish" in prompt
    assert "SECRET NOTE" not in prompt and "SECRET NOTE" not in fake.calls[0]["system_prompt"]
    assert fake.calls[0]["effort"] == "low" and fake.calls[0]["model"] == ai.polish_model
    assert "<short pause>" in fake.calls[0]["system_prompt"]
    jobs = [r["job"] for r in conn.execute("SELECT job FROM usage_log")]
    assert jobs == ["voice-script"]

    plain = service.record(conn, ai, service.load_item(conn, "word", ids["pies"]), TODAY,
                           opener=FakeGoogle((200, audio_answer())))
    assert plain.script_by == "plain"

    # Claude failing does not stop the recording either.
    monkeypatch.setattr(subscription, "ask", ScriptedAsk(subscription.SubscriptionError("limit")))
    segments, by = director.write_script(conn, ai, TODAY, "Un KOT!", "Italian", ["KOT"])
    assert by == "plain" and segments == script.plain("Un KOT!")
    conn.close()


def test_the_script_on_the_messages_api_is_logged_and_budgeted(voiced):
    ai = replace(voiced, voice_script="ai", polish_backend="api", voice_script_model="claude-sonnet-5-5")
    conn = open_db(ai)
    story = "Un KOT enorme!"
    answer = json.dumps({"segments": [{"text": "<gasp> Un KOT enorme!", "style": "shocked"}]})
    client = FakeClient([response([text(answer)], stop_reason="end_turn", model="claude-sonnet-5-5")])
    segments, by = director.write_script(conn, ai, TODAY, story, "Italian", ["KOT"], client)
    assert by == "ai" and segments == [{"text": "<gasp> Un KOT enorme!", "style": "shocked"}]
    request = client.requests[0]
    assert request["model"] == "claude-sonnet-5-5" and request["output_config"]["effort"] == "low"
    assert request["output_config"]["format"]["schema"] == director.SCHEMA
    assert conn.execute("SELECT job FROM usage_log").fetchone()["job"] == "voice-script"
    # Over the budget: no request, the plain script.
    costs.record_amount(conn, day=TODAY, job="x", model="claude-opus-5-5", cost_usd=5.0)
    assert director.write_script(conn, ai, TODAY, story, "Italian", [], FakeClient([]))[1] == "plain"
    conn.close()


def test_a_lesson_reads_its_story_and_first_example(voiced):
    conn = open_db(voiced)
    item = service.load_item(conn, "grammar", "narzednik-singolare")
    assert item.example_pl == "Piszę długopisem." and item.example_translation == "Scrivo con la penna."
    assert item.keywords == ["EMMA", "ONDA"] and item.language == "Italian"
    assert service.load_item(conn, "grammar", "nope") is None
    assert service.load_item(conn, "grammar", 5) is None
    assert service.load_item(conn, "word", "../1") is None
    assert service.load_item(conn, "word", 999) is None
    assert service.load_item(conn, "song", "x") is None
    conn.close()


# ---------- the queue ----------


class GatedGoogle(FakeGoogle):
    """Holds every answer until the test opens the gate."""

    def __init__(self, n):
        super().__init__(*[(200, audio_answer())] * n)
        self.gate = threading.Event()
        self.entered = threading.Event()

    def __call__(self, request, timeout=None):
        self.entered.set()
        assert self.gate.wait(10)
        return super().__call__(request, timeout)


def test_the_queue_records_one_at_a_time_without_duplicates_and_holds_five(voiced):
    words = ["kot", "pies", "dom", "ser", "las", "mak", "rak"]
    ids = seed(voiced, *words)
    google = GatedGoogle(6)
    jobs = service.VoiceJobs(voiced, opener=google)
    assert jobs.start("word", str(ids["kot"]))
    assert google.entered.wait(10)
    assert jobs.state("word", str(ids["kot"])) == "recording"
    assert jobs.start("word", str(ids["kot"]))  # already recording: not queued twice
    for w in words[1:6]:
        assert jobs.start("word", str(ids[w]))
    assert jobs.start("word", str(ids["pies"]))  # already queued
    assert not jobs.start("word", str(ids["rak"]))  # the queue is full
    google.gate.set()
    jobs.wait(10)
    assert len(google.requests) == 6
    conn = open_db(voiced)
    assert set(service.word_urls(conn, voiced, conn.execute("SELECT * FROM words").fetchall())) == {
        ids[w] for w in words[:6]
    }
    assert jobs.state("word", str(ids["kot"])) is None
    conn.close()


# ---------- the page's API ----------


def make_client(settings, opener=None):
    jobs = service.VoiceJobs(settings, opener=opener or FakeGoogle())
    app = create_app(settings, NoAgent(), voice_jobs=jobs)
    client = TestClient(app, follow_redirects=False)
    client.headers.update({"Authorization": f"Bearer {TOKEN}"})
    return client, jobs


def test_a_word_goes_from_none_to_recording_to_ready(voiced):
    ids = seed(voiced, "kot")
    client, jobs = make_client(voiced, FakeGoogle((200, audio_answer())))
    with client:
        card_json = client.get(f"/api/polish/day/{TODAY}").json()["cards"][0]
        assert card_json["voice_url"] is None
        assert client.get("/api/voice", params={"kind": "word", "id": ids["kot"]}).json() == {
            "state": "none", "url": None, "message": "", "clips": None,
        }
        started = client.post("/api/voice", json={"kind": "word", "id": ids["kot"]})
        assert started.status_code == 200
        assert started.json()["state"] in ("recording", "ready")
        jobs.wait(10)
        ready = client.get("/api/voice", params={"kind": "word", "id": str(ids["kot"])}).json()
        assert ready["state"] == "ready" and ready["url"].startswith("/media/voice/word-")
        assert client.post("/api/voice", json={"kind": "word", "id": str(ids["kot"])}).json() == ready
        assert client.get(f"/api/polish/day/{TODAY}").json()["cards"][0]["voice_url"] == ready["url"]
        audio = client.get(ready["url"])
        assert audio.status_code == 200 and audio.content[:4] == b"RIFF"
        assert audio.headers["content-type"] == "audio/wav"
        assert audio.headers["cache-control"] == "private, max-age=31536000, immutable"
        assert audio.headers["x-content-type-options"] == "nosniff"


def test_review_cards_and_grammar_lessons_carry_voice_url(voiced):
    seed(voiced, "kot", day=TODAY - timedelta(days=1))  # due today
    client, jobs = make_client(voiced, FakeGoogle((200, audio_answer())))
    with client:
        assert client.get("/api/polish/review").json()[0]["voice_url"] is None
        lessons = client.get("/api/grammar").json()["sections"][0]["lessons"]
        assert [lesson["voice_url"] for lesson in lessons] == [None, None]
        state = client.post("/api/voice", json={"kind": "grammar", "id": "narzednik-singolare"}).json()
        assert state["state"] in ("recording", "ready")
        jobs.wait(10)
        lessons = client.get("/api/grammar").json()["sections"][0]["lessons"]
        assert lessons[0]["voice_url"].startswith("/media/voice/grammar-narzednik-singolare-")
        assert lessons[1]["voice_url"] is None
        assert client.get(lessons[0]["voice_url"]).status_code == 200


def test_off_without_a_key(settings, course):
    ids = seed(settings, "kot")
    guarded = replace(settings, access_token=TOKEN)
    client, _ = make_client(guarded)
    with client:
        off = {"state": "off", "url": None, "message": "", "clips": None}
        assert client.post("/api/voice", json={"kind": "word", "id": ids["kot"]}).json() == off
        assert client.get("/api/voice", params={"kind": "grammar", "id": "narzednik-singolare"}).json() == off
        assert client.get(f"/api/polish/day/{TODAY}").json()["cards"][0]["voice_url"] is None


def test_off_with_voice_off(voiced):
    ids = seed(voiced, "kot")
    client, _ = make_client(replace(voiced, voice=False))
    with client:
        assert client.post("/api/voice", json={"kind": "word", "id": ids["kot"]}).json()["state"] == "off"


def test_an_error_is_one_sentence_and_a_new_post_tries_again(voiced, caplog):
    ids = seed(voiced, "kot")
    google = FakeGoogle(
        (400, documented_error("invalid_request", f"raw provider text {MARKER}")),
        (200, audio_answer()),
    )
    client, jobs = make_client(voiced, google)
    with client:
        client.post("/api/voice", json={"kind": "word", "id": ids["kot"]})
        jobs.wait(10)
        error = client.get("/api/voice", params={"kind": "word", "id": ids["kot"]})
        assert error.status_code == 200
        body = error.json()
        assert body["state"] == "error" and body["url"] is None
        assert body["message"] == gemini.REFUSED and "raw provider" not in body["message"]
        assert MARKER not in error.text and MARKER not in caplog.text
        again = client.post("/api/voice", json={"kind": "word", "id": ids["kot"]}).json()
        assert again["state"] in ("recording", "ready")
        jobs.wait(10)
        assert client.get("/api/voice", params={"kind": "word", "id": ids["kot"]}).json()["state"] == "ready"


def test_limit_is_reported_with_a_sentence(voiced):
    ids = seed(voiced, "kot")
    client, _ = make_client(replace(voiced, voice_max_per_day=0))
    with client:
        state = client.post("/api/voice", json={"kind": "word", "id": ids["kot"]}).json()
        assert state["state"] == "limit" and state["url"] is None and state["message"].endswith(".")
        conn = client.app.state.conn
        service.note_google_limit(conn, 90 * 60)
    client, _ = make_client(voiced)
    with client:
        state = client.get("/api/voice", params={"kind": "word", "id": ids["kot"]}).json()
        assert state == {"state": "limit", "url": None, "clips": None,
                         "message": gemini.DAILY_LIMIT + " It starts again in about 1 h 30 min."}


def test_a_crash_in_the_recorder_is_an_error_not_a_5xx(voiced):
    ids = seed(voiced, "kot")
    client, jobs = make_client(voiced, FakeGoogle(RuntimeError("boom")))
    with client:
        client.post("/api/voice", json={"kind": "word", "id": ids["kot"]})
        jobs.wait(10)
        state = client.get("/api/voice", params={"kind": "word", "id": ids["kot"]})
        assert state.status_code == 200 and state.json()["state"] == "error"
        assert "boom" not in state.json()["message"]


def test_unknown_story_is_404_and_a_malformed_body_is_422(voiced):
    ids = seed(voiced, "kot")
    client, _ = make_client(voiced)
    with client:
        for body in ({"kind": "song", "id": ids["kot"]}, {"kind": "word", "id": 999},
                     {"kind": "word", "id": "kot"}, {"kind": "grammar", "id": "nope"},
                     {"kind": "grammar", "id": 3}):
            assert client.post("/api/voice", json=body).status_code == 404, body
        assert client.get("/api/voice", params={"kind": "song", "id": "1"}).status_code == 404
        for body in ({"kind": "word"}, {"id": 1}, {"kind": "word", "id": [1]}, {"kind": "word", "id": 1.5},
                     {"kind": "word", "id": None}, {"kind": "word", "id": "x" * 101}):
            assert client.post("/api/voice", json=body).status_code == 422, body
        assert client.get("/api/voice", params={"kind": "word"}).status_code == 422


def test_the_voice_api_and_files_need_the_same_sign_in(voiced):
    ids = seed(voiced, "kot")
    client, jobs = make_client(voiced, FakeGoogle((200, audio_answer())))
    with client:
        client.post("/api/voice", json={"kind": "word", "id": ids["kot"]})
        jobs.wait(10)
        url = client.get("/api/voice", params={"kind": "word", "id": ids["kot"]}).json()["url"]
        stranger = TestClient(client.app)
        assert stranger.get(url).status_code == 401
        assert stranger.get("/api/voice", params={"kind": "word", "id": ids["kot"]}).status_code == 401
        assert stranger.post("/api/voice", json={"kind": "word", "id": ids["kot"]}).status_code == 401
        # Signed in with the cookie, a change needs the X-Companion header.
        stranger.post("/api/login", json={"token": TOKEN}, headers={"X-Companion": "1"})
        assert stranger.post("/api/voice", json={"kind": "word", "id": ids["kot"]}).status_code == 403
        assert stranger.post("/api/voice", json={"kind": "word", "id": ids["kot"]},
                             headers={"X-Companion": "1"}).status_code == 200
        assert stranger.get(url).status_code == 200


def test_the_media_route_refuses_other_names(voiced):
    secret = voiced.data_dir / "companion.db"
    (voiced.data_dir / "media" / "voice").mkdir(parents=True)
    (voiced.data_dir / "media" / "voice" / "notes.txt").write_text("x")
    client, _ = make_client(voiced)
    with client:
        for name in ("..%2Fcompanion.db", "notes.txt", "word-1-abc.wav", "word-1-0123456789ab.ogg",
                     "word-1-0123456789ab.wav", "WORD-1-0123456789ab.wav", "word-..-0123456789ab.wav"):
            assert client.get(f"/media/voice/{name}").status_code == 404, name
        assert client.get("/media/voice/../../companion.db").status_code == 404
        assert secret.exists()


# ---------- the daily run and the command line ----------


def run_args(**kw):
    return argparse.Namespace(**({"date": TODAY, "extra": None, "no_pictures": True} | kw))


def plan_run(voiced, monkeypatch):
    monkeypatch.setenv(subscription.TOKEN_ENV, "test-token")
    plan = replace(voiced, polish_backend="subscription")
    conn = open_db(plan)
    db.set_words_per_day(conn, 1)
    monkeypatch.setattr(subscription, "ask", ScriptedAsk({"cards": [card("kot", scene="Un KOT balla!")]}))
    return plan, conn


def test_the_daily_run_records_new_words_then_older_stories(voiced, monkeypatch, capsys):
    seed(voiced, "pies", "dom", day=TODAY - timedelta(days=3))
    plan, conn = plan_run(replace(voiced, voice_backfill_per_day=2), monkeypatch)
    google = FakeGoogle(*[(200, audio_answer())] * 3)
    monkeypatch.setattr(urllib.request, "urlopen", google)
    assert cli.cmd_polish_run(conn, plan, run_args()) == 0
    texts = [r["body"]["input"][0]["content"][2]["text"] for r in google.requests]  # after keyword + word
    assert texts == ["Un KOT balla!", "Un DOM enorme balla sul tavolo!", "Un PIES enorme balla sul tavolo!"]
    assert "Voice: recorded 3 story(ies)." in capsys.readouterr().out
    conn.close()


@pytest.mark.parametrize("failure", [
    (403, documented_error("permission_denied")),
    (429, documented_error("quota_exceeded")),
    RuntimeError("unexpected"),
])
def test_the_daily_run_never_fails_because_of_the_voice(voiced, monkeypatch, capsys, failure):
    plan, conn = plan_run(voiced, monkeypatch)
    monkeypatch.setattr(urllib.request, "urlopen", FakeGoogle(failure))
    assert cli.cmd_polish_run(conn, plan, run_args()) == 0
    out = capsys.readouterr().out
    assert out.count("Voice:") == 1 and MARKER not in out
    assert db.get_word(conn, "kot") is not None
    conn.close()


def test_the_daily_run_without_a_key_skips_the_voice(settings, monkeypatch, capsys):
    plan, conn = plan_run(settings, monkeypatch)
    monkeypatch.setattr(urllib.request, "urlopen", FakeGoogle())
    assert cli.cmd_polish_run(conn, plan, run_args()) == 0
    assert "Voice" not in capsys.readouterr().out
    conn.close()


def record_args(**kw):
    return argparse.Namespace(**({"limit": None, "kind": None, "again": None} | kw))


def test_voice_record_by_hand(voiced, monkeypatch, capsys):
    ids = seed(voiced, "kot", "pies")
    conn = open_db(voiced)
    monkeypatch.setattr(urllib.request, "urlopen", FakeGoogle(*[(200, audio_answer(wav(1.5)))] * 4))
    assert cli.cmd_voice_record(conn, voiced, record_args(limit=1, kind="word")) == 0
    out = capsys.readouterr().out
    assert f"word {ids['pies']} (pies): 1.5 s, 2 tag(s), plain script" in out
    assert cli.cmd_voice_record(conn, voiced, record_args(kind="grammar")) == 0
    out = capsys.readouterr().out
    assert "grammar narzednik-singolare" in out and "Recorded 2 story(ies)." in out
    # --again records a story even if it has a fresh recording; an unknown id is reported.
    assert cli.cmd_voice_record(conn, voiced, record_args(again=[str(ids["pies"]), "999"])) == 1
    captured = capsys.readouterr()
    assert f"word {ids['pies']}" in captured.out and "No word story '999'" in captured.err
    conn.close()


def test_voice_record_stops_on_the_daily_limit_and_without_a_key(voiced, settings, monkeypatch, capsys):
    seed(voiced, "kot")
    conn = open_db(voiced)
    monkeypatch.setattr(urllib.request, "urlopen", FakeGoogle((429, documented_error("quota_exceeded"))))
    assert cli.cmd_voice_record(conn, voiced, record_args()) == 0
    assert "Paused:" in capsys.readouterr().err
    monkeypatch.delenv("GEMINI_API_KEY")
    assert cli.cmd_voice_record(conn, voiced, record_args()) == 1
    assert "GEMINI_API_KEY" in capsys.readouterr().err
    conn.close()


def test_voice_check_and_status(voiced, monkeypatch, capsys):
    seed(voiced, "kot")
    conn = open_db(voiced)
    google = FakeGoogle(
        (200, {"voices": [{"id": "fola-1", "display_name": "Fola"}]}),
        (200, audio_answer(wav(0.75))),
    )
    monkeypatch.setattr(urllib.request, "urlopen", google)
    fola = replace(voiced, voice_name="Fola")
    assert cli.cmd_voice_check(conn, fola, argparse.Namespace(text=cli.CHECK_TEXT)) == 0
    out = capsys.readouterr().out
    assert "Key present: yes" in out and MARKER not in out
    assert "Fola -> fola-1" in out and "generation_config.speech_config" in out and "audio/wav" in out
    assert "0.75 s" in out
    path = voiced.data_dir / "tmp" / "voice-check.wav"
    assert str(path) in out and path.read_bytes()[:4] == b"RIFF"
    sent = google.requests[1]["body"]["input"][0]["content"][0]["text"]
    assert sent == "Ciao! <gasp> Questa è una prova. <laugh>"

    assert cli.cmd_voice_status(conn, fola, argparse.Namespace()) == 0
    out = capsys.readouterr().out
    assert "Natural voice: on" in out and "Recorded: 0   waiting: 3   failed: 0" in out
    assert "Today: 1 of 150 recordings" in out

    monkeypatch.setattr(urllib.request, "urlopen", FakeGoogle((401, documented_error("authentication"))))
    assert cli.cmd_voice_check(conn, voiced, argparse.Namespace(text="Ciao")) == 1
    assert "refused the voice key" in capsys.readouterr().err
    monkeypatch.delenv("GEMINI_API_KEY")
    assert cli.cmd_voice_check(conn, voiced, argparse.Namespace(text="Ciao")) == 1
    assert "Key present: no" in capsys.readouterr().out
    assert cli.cmd_voice_status(conn, voiced, argparse.Namespace()) == 0
    assert "off (no GEMINI_API_KEY)" in capsys.readouterr().out
    conn.close()


def test_the_parser_knows_the_voice_commands():
    parser = cli.build_parser()
    args = parser.parse_args(["voice", "record", "--limit", "3", "--kind", "grammar", "--again", "a", "--again", "b"])
    assert args.func is cli.cmd_voice_record and args.limit == 3 and args.again == ["a", "b"]
    assert parser.parse_args(["voice", "check"]).text == cli.CHECK_TEXT
    assert parser.parse_args(["voice", "status"]).func is cli.cmd_voice_status


def test_settings_from_the_environment(monkeypatch):
    from companion.config import Settings

    monkeypatch.setenv("VOICE", "off")
    monkeypatch.setenv("VOICE_FORMAT", "mp3")
    monkeypatch.setenv("VOICE_MAX_PER_DAY", "10")
    s = Settings.from_env()
    assert not s.voice and s.voice_format == "mp3" and s.voice_max_per_day == 10
    assert s.voice_name == "Puck" and s.voice_fallback_name == "Puck" and s.voice_script == "ai"
    assert s.voice_model == "gemini-3.8-flash-tts" and s.voice_backfill_per_day == 20
    monkeypatch.setenv("VOICE_FORMAT", "ogg")
    with pytest.raises(ValueError, match="VOICE_FORMAT"):
        Settings.from_env()


# ---------- found in review ----------


def test_the_worker_survives_a_database_error_and_records_the_rest(voiced, monkeypatch):
    import sqlite3

    ids = seed(voiced, "kot", "pies")
    google = GatedGoogle(1)
    jobs = service.VoiceJobs(voiced, opener=google)
    real = service.load_item
    calls = []

    def flaky(conn, kind, item_id):
        calls.append(item_id)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(conn, kind, item_id)

    monkeypatch.setattr(service, "load_item", flaky)
    jobs.start("word", str(ids["kot"]))
    jobs.start("word", str(ids["pies"]))
    google.gate.set()
    jobs.wait(10)
    assert jobs.state("word", str(ids["pies"])) is None and jobs._thread is None
    conn = open_db(voiced)
    assert set(service.word_urls(conn, voiced, conn.execute("SELECT * FROM words").fetchall())) == {ids["pies"]}
    conn.close()


def test_a_story_left_waiting_by_a_dead_worker_starts_one_again(voiced):
    ids = seed(voiced, "kot")
    jobs = service.VoiceJobs(voiced, opener=FakeGoogle((200, audio_answer())))
    jobs._queue.append(("word", str(ids["kot"])))  # as a worker that ended badly leaves it
    assert jobs.start("word", str(ids["kot"]))
    jobs.wait(10)
    conn = open_db(voiced)
    assert service.word_urls(conn, voiced, db.cards_for_day(conn, TODAY))
    conn.close()


def test_a_story_google_will_not_read_does_not_hold_back_the_others(voiced):
    seed(voiced, "stary", day=TODAY - timedelta(days=2))
    seed(voiced, "nowy", day=TODAY - timedelta(days=1))
    two = replace(voiced, voice_backfill_per_day=2)
    conn = open_db(two)
    first = FakeGoogle((400, documented_error("safety")), (200, audio_answer()))
    result = service.record_daily(conn, two, TODAY, opener=first)
    assert list(result.failed) == ["nowy"] and [r.item.label for r in result.recorded] == ["stary"]
    # The next day the blocked story is left out of the backfill: the grammar lessons follow.
    later = FakeGoogle(*[(200, audio_answer())] * 2)
    result = service.record_daily(conn, two, TODAY + timedelta(days=1), opener=later)
    assert [r.item.kind for r in result.recorded] == ["grammar", "grammar"] and not result.failed
    conn.close()


def test_the_daily_run_stops_when_google_is_busy(voiced, monkeypatch):
    monkeypatch.setattr(gemini.time, "sleep", lambda s: None)
    seed(voiced, "kot", "pies", day=TODAY - timedelta(days=1))
    conn = open_db(voiced)
    busy = FakeGoogle(*[(503, documented_error("service_unavailable"))] * 3)
    result = service.record_daily(conn, voiced, TODAY, opener=busy)
    assert len(busy.requests) == 3 and result.stopped == gemini.BUSY and not result.recorded
    conn.close()


def test_a_new_take_of_the_same_text_gets_a_new_name(voiced):
    ids = seed(voiced, "kot")
    conn = open_db(voiced)
    item = service.load_item(conn, "word", ids["kot"])
    first = service.record(conn, voiced, item, TODAY, opener=FakeGoogle((200, audio_answer(wav(1.0)))))
    second = service.record(conn, voiced, item, TODAY, opener=FakeGoogle((200, audio_answer(wav(2.0)))))
    assert first.url != second.url and second.path.is_file() and not first.path.exists()
    assert service.FILE_NAME.match(second.path.name)
    assert service.word_urls(conn, voiced, db.cards_for_day(conn, TODAY)) == {ids["kot"]: second.url}
    conn.close()


def test_a_unicode_digit_id_is_404_not_500(voiced):
    seed(voiced, "kot")
    client, _ = make_client(voiced)
    with client:
        assert client.get("/api/voice", params={"kind": "word", "id": "²"}).status_code == 404
        assert client.post("/api/voice", json={"kind": "word", "id": "²"}).status_code == 404


def test_a_recording_that_ends_between_the_reads_is_ready_not_none(voiced, monkeypatch):
    ids = seed(voiced, "kot")
    conn = open_db(voiced)
    jobs = service.VoiceJobs(voiced)
    item = service.load_item(conn, "word", ids["kot"])

    def ends_now(kind, item_id):
        # The job saves its row just as the page asks: by now it is no longer "recording".
        service.record(conn, voiced, item, TODAY, opener=FakeGoogle((200, audio_answer())))
        return None

    monkeypatch.setattr(jobs, "state", ends_now)
    state = service.page_state(conn, voiced, jobs, "word", ids["kot"], TODAY, start=False)
    assert state["state"] == "ready"
    conn.close()


def test_the_page_policy_lets_the_audio_element_load_recordings():
    from companion.web import PAGE_CSP

    assert "media-src 'self'" in PAGE_CSP


# What a free key really answers once its 10 requests of the day are used (December 2026).
FREE_TIER_LIMIT = json.dumps({"error": {"code": "too_many_requests", "message": (
    "Rate limit exceeded for model gemini-3.8-flash-tts (limit: 10 requests per day on Free Tier). "
    "Please retry in 1h28m25s or upgrade your tier at https://ai.dev/rate-limit.")}}).encode()


def test_the_free_tiers_daily_limit_stops_the_batch_at_once_and_is_not_held_against_the_stories(voiced):
    ids = seed(voiced, "kot", "pies", "dom")
    conn = open_db(voiced)
    google = FakeGoogle((429, FREE_TIER_LIMIT))
    result = service.record_many(conn, voiced, service.waiting(conn, voiced, "word"), TODAY, opener=google)
    # One request in all: no second try for the first story, none for the others.
    assert len(google.requests) == 1
    assert result.limited and not result.recorded and not result.failed
    assert "starts again in about 1 h 30 min" in result.stopped
    assert conn.execute("SELECT COUNT(*) FROM voice_tracks WHERE state = 'error'").fetchone()[0] == 0
    # Until Google's day starts again nothing is tried; after it, recording goes on.
    now = service.clock()
    assert service.limit_message(conn, voiced, TODAY, now=now + timedelta(hours=1)) is not None
    assert service.limit_message(conn, voiced, TODAY, now=now + timedelta(hours=1, minutes=31)) is None
    assert len(ids) == 3
    conn.close()


def test_the_limit_memory_without_a_named_wait_and_with_old_or_odd_values(voiced):
    conn = open_db(voiced)
    evening = datetime(2026, 12, 9, 21, 0, tzinfo=timezone.utc)
    service.note_google_limit(conn, None, now=evening)  # until midnight Pacific time
    assert service.google_limited_until(conn, evening) == datetime(2026, 12, 10, 8, 5, tzinfo=timezone.utc)
    assert service.google_limited_until(conn, datetime(2026, 12, 10, 8, 6, tzinfo=timezone.utc)) is None
    early = datetime(2026, 12, 9, 6, 30, tzinfo=timezone.utc)
    service.note_google_limit(conn, None, now=early)
    assert service.google_limited_until(conn, early) == datetime(2026, 12, 9, 8, 5, tzinfo=timezone.utc)
    for odd in ("2026-12-09", "", "soon", "2026-12-09T10:00:00"):
        db.set_setting(conn, service.GOOGLE_LIMIT_SETTING, odd)
        assert service.google_limited_until(conn, early) is None
    assert service._about(50) == "about 1 min" and service._about(59 * 60) == "about 59 min"
    assert service._about(2 * 3600 + 2 * 60) == "about 2 h" and service._about(5305) == "about 1 h 30 min"
    conn.close()


# ---------- ahead of time: today's words are recorded before they are opened ----------


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


def keeper_for(settings, google, **kw):
    jobs = service.VoiceJobs(settings, opener=google, today=lambda: TODAY)
    clock = Clock()
    return service.VoiceKeeper(settings, jobs, today=lambda: TODAY, now=clock, **kw), jobs, clock


def recorded_words(settings):
    conn = open_db(settings)
    try:
        return set(service.word_urls(conn, settings, conn.execute("SELECT * FROM words").fetchall()))
    finally:
        conn.close()


def test_todays_words_are_recorded_ahead_one_at_a_time_and_only_todays(voiced):
    old = seed(voiced, "stary", day=TODAY - timedelta(days=1))
    ids = seed(voiced, "kot", "pies", "dom")
    google = FakeGoogle(*[(200, audio_answer())] * 3)
    keeper, jobs, _ = keeper_for(voiced, google)
    conn = open_db(voiced)
    handed = []
    while (word := keeper.next_word(conn)) is not None:
        handed.append(word)
        jobs.wait(10)
    # In the order of the page, each once; yesterday's word and the lessons are left alone.
    assert handed == [str(ids[w]) for w in ("kot", "pies", "dom")]
    assert len(google.requests) == 3
    assert recorded_words(voiced) == set(ids.values()) and old["stary"] not in recorded_words(voiced)
    assert keeper.next_word(conn) is None and len(google.requests) == 3
    conn.close()


def test_the_keeper_waits_while_the_page_has_something_recording(voiced):
    ids = seed(voiced, "kot", "pies")
    google = GatedGoogle(2)
    keeper, jobs, _ = keeper_for(voiced, google)
    conn = open_db(voiced)
    assert jobs.start("word", str(ids["pies"]))  # the learner opened this story
    assert google.entered.wait(10)
    assert jobs.busy() and keeper.next_word(conn) is None
    google.gate.set()
    jobs.wait(10)
    assert not jobs.busy() and keeper.next_word(conn) == str(ids["kot"])
    jobs.wait(10)
    assert recorded_words(voiced) == set(ids.values()) and len(google.requests) == 2
    conn.close()


def test_the_keeper_stops_at_googles_limit_and_goes_on_when_it_ends(voiced):
    ids = seed(voiced, "kot", "pies")
    google = FakeGoogle((200, audio_answer()), (429, FREE_TIER_LIMIT), (200, audio_answer()))
    keeper, jobs, _ = keeper_for(voiced, google)
    conn = open_db(voiced)
    assert keeper.next_word(conn) == str(ids["kot"])
    jobs.wait(10)
    assert keeper.next_word(conn) == str(ids["pies"])
    jobs.wait(10)
    assert len(google.requests) == 2
    for _ in range(3):  # limited: nothing is asked, however often it looks
        assert keeper.next_word(conn) is None
    assert len(google.requests) == 2
    # Google's day starts again: the word the limit stopped is recorded at once, with no
    # rest and no half-hour wait (the limit was not its fault).
    db.set_setting(conn, service.GOOGLE_LIMIT_SETTING, (service.clock() - timedelta(minutes=1)).isoformat())
    conn.commit()
    assert keeper.next_word(conn) == str(ids["pies"])
    jobs.wait(10)
    assert recorded_words(voiced) == set(ids.values()) and len(google.requests) == 3
    conn.close()


def test_the_keeper_stops_at_our_own_daily_cap(voiced):
    seed(voiced, "kot", "pies")
    capped = replace(voiced, voice_max_per_day=1)
    google = FakeGoogle((200, audio_answer()))
    keeper, jobs, _ = keeper_for(capped, google)
    conn = open_db(capped)
    assert keeper.next_word(conn) is not None
    jobs.wait(10)
    assert keeper.next_word(conn) is None and len(google.requests) == 1
    conn.close()


def test_a_failed_recording_rests_the_keeper_and_is_tried_once_more_only(voiced, monkeypatch):
    monkeypatch.setattr(gemini.time, "sleep", lambda s: None)
    ids = seed(voiced, "kot", "pies")
    refused = (400, documented_error("invalid_request"))
    google = FakeGoogle(refused, (200, audio_answer()), refused)
    keeper, jobs, clock = keeper_for(voiced, google)
    conn = open_db(voiced)
    kot, pies = str(ids["kot"]), str(ids["pies"])
    assert keeper.next_word(conn) == kot
    jobs.wait(10)
    asked = len(google.requests)
    assert asked >= 1 and recorded_words(voiced) == set()
    # It did not come out: nothing at all is tried for five minutes...
    assert keeper.next_word(conn) is None
    clock.now += service.KEEP_REST - 1
    assert keeper.next_word(conn) is None and len(google.requests) == asked
    # ... then the next word, while the failed one is left alone for half an hour.
    clock.now += 2
    assert keeper.next_word(conn) == pies
    jobs.wait(10)
    assert recorded_words(voiced) == {ids["pies"]}
    assert keeper.next_word(conn) is None
    clock.now += service.TRY_AGAIN_AFTER
    assert keeper.next_word(conn) == kot
    jobs.wait(10)
    asked = len(google.requests)
    # Twice is all the keeper tries in a day; the page's own request still can.
    clock.now += 10 * service.TRY_AGAIN_AFTER
    assert keeper.next_word(conn) is None
    clock.now += 10 * service.TRY_AGAIN_AFTER
    assert keeper.next_word(conn) is None and len(google.requests) == asked
    conn.close()


def test_a_story_google_will_not_read_is_not_asked_for_again_by_the_keeper(voiced):
    ids = seed(voiced, "kot", "pies")
    google = FakeGoogle((400, documented_error("safety")), (200, audio_answer()))
    keeper, jobs, clock = keeper_for(voiced, google)
    conn = open_db(voiced)
    assert keeper.next_word(conn) == str(ids["kot"])
    jobs.wait(10)
    assert keeper.next_word(conn) is None  # the rest starts when the failure is seen
    clock.now += service.KEEP_REST + 1
    assert keeper.next_word(conn) == str(ids["pies"])
    jobs.wait(10)
    # Even with nothing remembered, the blocked story is left alone.
    conn.execute("DELETE FROM settings WHERE key = ?", (service.KEEPER_SETTING,))
    conn.commit()
    fresh, jobs2, _ = keeper_for(voiced, FakeGoogle())
    assert fresh.next_word(conn) is None and not jobs2.busy()
    conn.close()


def test_a_recording_the_page_would_not_use_is_never_asked_for_twice(voiced, monkeypatch):
    ids = seed(voiced, "kot")
    google = FakeGoogle((200, audio_answer()))
    keeper, jobs, clock = keeper_for(voiced, google)
    conn = open_db(voiced)
    assert keeper.next_word(conn) == str(ids["kot"])
    jobs.wait(10)
    # Saved as ready, yet not fresh for the page (its file is gone, say).
    for path in service.voice_dir(voiced).iterdir():
        path.unlink()
    assert keeper.next_word(conn) is None
    clock.now += 100 * service.TRY_AGAIN_AFTER
    assert keeper.next_word(conn) is None and len(google.requests) == 1
    conn.close()


def test_the_keeper_does_nothing_without_a_key_or_with_the_voice_off(voiced, monkeypatch):
    seed(voiced, "kot")
    conn = open_db(voiced)
    off, jobs, _ = keeper_for(replace(voiced, voice=False), FakeGoogle())
    assert off.next_word(conn) is None and not jobs.busy()
    monkeypatch.delenv("GEMINI_API_KEY")
    keyless, jobs, _ = keeper_for(voiced, FakeGoogle())
    assert keyless.next_word(conn) is None and not jobs.busy()
    conn.close()


def test_a_new_day_forgets_yesterdays_tries(voiced, monkeypatch):
    monkeypatch.setattr(gemini.time, "sleep", lambda s: None)
    ids = seed(voiced, "kot")
    kot, tomorrow = str(ids["kot"]), TODAY + timedelta(days=1)
    day, clock = [TODAY], Clock()
    refused = (400, documented_error("invalid_request"))
    google = FakeGoogle(refused, refused, (200, audio_answer()))
    jobs = service.VoiceJobs(voiced, opener=google, today=lambda: day[0])
    keeper = service.VoiceKeeper(voiced, jobs, today=lambda: day[0], now=clock)
    conn = open_db(voiced)
    for _ in range(service.TRIES_A_DAY):
        assert keeper.next_word(conn) == kot
        jobs.wait(10)
        assert keeper.next_word(conn) is None
        clock.now += service.TRY_AGAIN_AFTER + 1
    assert keeper.next_word(conn) is None  # both tries of the day are used
    jobs.wait(10)
    assert keeper.next_word(conn) is None  # ... and that last look started a rest
    # The same word is on tomorrow's page: a new day starts with no tries and no rest.
    conn.execute("UPDATE words SET added_on = ? WHERE id = ?", (tomorrow.isoformat(), ids["kot"]))
    conn.commit()
    assert keeper.next_word(conn) is None  # still today: nothing of today's is left
    day[0] = tomorrow
    assert keeper.next_word(conn) == kot
    jobs.wait(10)
    assert recorded_words(voiced) == {ids["kot"]} and len(google.requests) == 3
    conn.close()


def test_a_restart_of_the_service_gives_a_failing_word_no_new_tries(voiced, monkeypatch):
    monkeypatch.setattr(gemini.time, "sleep", lambda s: None)
    ids = seed(voiced, "kot", "pies")
    kot, pies = str(ids["kot"]), str(ids["pies"])
    refused = (400, documented_error("invalid_request"))
    google = FakeGoogle(refused, (200, audio_answer()), refused)
    conn = open_db(voiced)

    def restarted(at):
        jobs = service.VoiceJobs(voiced, opener=google, today=lambda: TODAY)
        clock = Clock()
        clock.now = at
        return service.VoiceKeeper(voiced, jobs, today=lambda: TODAY, now=clock), jobs, clock

    first, jobs, clock = restarted(Clock().now)
    assert first.next_word(conn) == kot
    jobs.wait(10)
    assert first.next_word(conn) is None  # the failure is seen: a rest begins
    asked = len(google.requests)
    # A new process a minute later: still resting, and "kot" keeps its try.
    second, jobs, clock = restarted(clock.now + 60)
    assert second.next_word(conn) is None and not jobs.busy()
    clock.now += service.KEEP_REST
    assert second.next_word(conn) == pies  # not "kot": its half hour is not over
    jobs.wait(10)
    assert second.next_word(conn) is None and len(google.requests) == asked + 1
    # Another process, after the half hour: the second and last try of the day.
    third, jobs, clock = restarted(clock.now + service.TRY_AGAIN_AFTER)
    assert third.next_word(conn) == kot
    jobs.wait(10)
    asked = len(google.requests)
    fourth, jobs, clock = restarted(clock.now + 10 * service.TRY_AGAIN_AFTER)
    assert fourth.next_word(conn) is None and not jobs.busy() and len(google.requests) == asked
    # A recording that is ready but not used is remembered the same way.
    conn.close()


def test_a_ready_but_unused_recording_is_remembered_across_a_restart(voiced):
    ids = seed(voiced, "kot")
    google = FakeGoogle((200, audio_answer()))
    keeper, jobs, clock = keeper_for(voiced, google)
    conn = open_db(voiced)
    assert keeper.next_word(conn) == str(ids["kot"])
    jobs.wait(10)
    for path in service.voice_dir(voiced).iterdir():
        path.unlink()
    assert keeper.next_word(conn) is None
    again, jobs2, clock2 = keeper_for(voiced, google)
    clock2.now = clock.now + 100 * service.TRY_AGAIN_AFTER
    assert again.next_word(conn) is None and not jobs2.busy() and len(google.requests) == 1
    conn.close()


def test_what_the_keeper_remembers_survives_odd_values(voiced):
    ids = seed(voiced, "kot")
    conn = open_db(voiced)
    for odd in ("not json", "[]", '{"day": "%s"}' % TODAY, '{"day": "%s", "tries": {"1": "x"}}' % TODAY,
                '{"day": "%s", "tries": {}, "rest_until": "soon"}' % TODAY):
        db.set_setting(conn, service.KEEPER_SETTING, odd)
        keeper, jobs, _ = keeper_for(voiced, GatedGoogle(1))
        assert keeper.next_word(conn) == str(ids["kot"]), odd
        jobs.opener.gate.set()
        jobs.wait(10)
        conn.execute("DELETE FROM voice_tracks")
        conn.commit()
    # A rest saved by a clock that then jumped back never lasts longer than a rest does.
    db.set_setting(conn, service.KEEPER_SETTING, json.dumps(
        {"day": TODAY.isoformat(), "tries": {}, "rest_until": Clock().now + 10**7}))
    keeper, jobs, clock = keeper_for(voiced, FakeGoogle((200, audio_answer())))
    assert keeper.next_word(conn) is None
    clock.now += service.KEEP_REST + 1
    assert keeper.next_word(conn) == str(ids["kot"])
    jobs.wait(10)
    conn.close()


def test_the_daily_job_leaves_todays_words_to_the_keeper(voiced):
    old = seed(voiced, "stary", day=TODAY - timedelta(days=1))
    seed(voiced, "kot", "pies")
    ahead = replace(voiced, voice_ahead=True, voice_backfill_per_day=1)
    conn = open_db(ahead)
    google = FakeGoogle((200, audio_answer()))
    result = service.record_daily(conn, ahead, TODAY, opener=google)
    # One request: the older story. Today's two are neither recorded nor taken as backfill.
    assert [r.item.label for r in result.recorded] == ["stary"] and len(google.requests) == 1
    assert recorded_words(ahead) == {old["stary"]}
    conn.close()


def test_a_batch_skips_a_story_recorded_meanwhile(voiced):
    ids = seed(voiced, "kot", "pies")
    conn = open_db(voiced)
    todo = service.waiting(conn, voiced, "word")
    assert len(todo) == 2
    # Before the batch reaches it, the web service records the first of its list.
    service.record(conn, voiced, todo[0], TODAY, opener=FakeGoogle((200, audio_answer())))
    google = FakeGoogle((200, audio_answer()))
    result = service.record_many(conn, voiced, todo, TODAY, opener=google)
    assert len(google.requests) == 1 and [r.item.item_id for r in result.recorded] == [todo[1].item_id]
    assert recorded_words(voiced) == set(ids.values())
    conn.close()


def wait_until(check, seconds=10.0):
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_the_keepers_thread_records_todays_words_and_stops(voiced):
    ids = seed(voiced, "kot", "pies")
    google = FakeGoogle(*[(200, audio_answer())] * 2)
    jobs = service.VoiceJobs(voiced, opener=google, today=lambda: TODAY)
    keeper = service.VoiceKeeper(voiced, jobs, today=lambda: TODAY, every=0.02, busy_every=0.01)
    keeper.start()
    keeper.start()  # a second start is the same thread
    try:
        assert wait_until(lambda: recorded_words(voiced) == set(ids.values()))
    finally:
        keeper.stop()
    assert len(google.requests) == 2
    assert not any(t.name == "voice-keeper" and t.is_alive() for t in threading.enumerate())


def test_the_keepers_thread_survives_a_look_that_fails(voiced, monkeypatch, caplog):
    ids = seed(voiced, "kot")
    google = FakeGoogle((200, audio_answer()))
    jobs = service.VoiceJobs(voiced, opener=google, today=lambda: TODAY)
    keeper = service.VoiceKeeper(voiced, jobs, today=lambda: TODAY, every=0.02, busy_every=0.01)
    real, calls = keeper.next_word, []

    def flaky(conn):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(conn)

    monkeypatch.setattr(keeper, "next_word", flaky)
    keeper.start()
    try:
        assert wait_until(lambda: recorded_words(voiced) == set(ids.values()))
    finally:
        keeper.stop()
    assert "a look failed" in caplog.text


def test_the_web_service_records_todays_words_without_being_asked(voiced):
    ids = seed(voiced, "kot")
    ahead = replace(voiced, voice_ahead=True)
    jobs = service.VoiceJobs(ahead, opener=FakeGoogle((200, audio_answer())))
    app = create_app(ahead, NoAgent(), voice_jobs=jobs)
    client = TestClient(app, follow_redirects=False)
    client.headers.update({"Authorization": f"Bearer {TOKEN}"})
    with client:
        assert app.state.voice_keeper is not None

        def ready():
            return client.get("/api/voice", params={"kind": "word", "id": ids["kot"]}).json()["state"] == "ready"

        assert wait_until(ready)  # no POST was ever sent
        assert client.get(f"/api/polish/day/{TODAY}").json()["cards"][0]["voice_url"]
    assert not any(t.name == "voice-keeper" and t.is_alive() for t in threading.enumerate())


def test_no_keeper_unless_asked_for_and_never_without_a_key(voiced, settings, monkeypatch):
    client, _ = make_client(voiced)
    with client:
        assert client.app.state.voice_keeper is None  # the tests' settings do not ask for it
    monkeypatch.delenv("GEMINI_API_KEY")
    app = create_app(replace(settings, voice_ahead=True, access_token=TOKEN), NoAgent())
    with TestClient(app):
        assert app.state.voice_keeper is None


def test_recording_ahead_is_on_by_default_in_the_environment(monkeypatch):
    from companion.config import Settings

    monkeypatch.delenv("VOICE_AHEAD", raising=False)
    assert Settings.from_env().voice_ahead
    monkeypatch.setenv("VOICE_AHEAD", "off")
    assert not Settings.from_env().voice_ahead
