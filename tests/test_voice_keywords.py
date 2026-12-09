"""The cartoon's keywords and the Polish word in the same recording as the story: the
request, the clips stored and given to the page, a failed cut, the version bump, the new
column and the hash. Google is a scripted stand-in."""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import urllib.request
from dataclasses import replace

import pytest

from companion import cli, db
from companion.voice import clips, script, service

from conftest import card
from test_voice_clips import card_parts, recording
from test_voice_gemini import FakeGoogle, audio_answer, wav
from test_voice_service import TODAY, course, make_client, open_db, seed, voiced  # noqa: F401 (fixtures)

CHAIN = [
    {"part": "ko", "keyword": "POLLO"},
    {"part": "t", "keyword": "bava (drool)"},
    {"part": "a", "keyword": "Ciao"},
]


def seed_chain(settings, word="kot", chain=CHAIN):
    conn = db.connect(settings.db_path)
    db.add_card(conn, card(word, scene=f"Un {word.upper()} enorme balla!", sound_parts=chain), TODAY)
    word_id = db.get_word(conn, word)["id"]
    conn.close()
    return word_id


def cuttable(n: int) -> bytes:
    return recording(*card_parts(n))


def test_the_request_holds_the_keywords_then_the_word_then_the_story(voiced):
    word_id = seed_chain(voiced)
    conn = open_db(voiced)
    fake = FakeGoogle((200, audio_answer(cuttable(3))))
    done = service.record(conn, voiced, service.load_item(conn, "word", word_id), TODAY, opener=fake)
    body = fake.requests[0]["body"]
    sent = body["input"][0]["content"]
    assert [c["text"] for c in sent] == [
        "Pollo. <long pause>", "bava. <long pause>", "Ciao. <long pause>", "kot. <long pause>",
        "Un KOT enorme balla!", "<short pause> To jest kot.", "<short pause> This is a kot-en.",
    ]
    styles = [c["annotations"][0]["style"] for c in sent[:4]]
    assert styles == [script.KEYWORD_STYLE] * 3 + [script.POLISH_STYLE]
    assert "mime_type" not in body["response_format"]  # WAV: the clips need PCM
    assert done.keywords == 3 and done.clips is not None and len(done.clips["keywords"]) == 3
    assert done.tags == 2  # the story's own tags; the long pauses are not counted
    conn.close()


def test_a_wav_is_asked_for_even_when_the_format_is_mp3(voiced):
    word_id = seed_chain(voiced)
    conn = open_db(voiced)
    fake = FakeGoogle((200, audio_answer(cuttable(3))))
    service.record(conn, replace(voiced, voice_format="mp3"), service.load_item(conn, "word", word_id), TODAY,
                   opener=fake)
    assert "mime_type" not in fake.requests[0]["body"]["response_format"]
    conn.close()


def test_with_voice_keywords_off_the_story_is_recorded_alone(voiced):
    word_id = seed_chain(voiced)
    conn = open_db(voiced)
    alone = replace(voiced, voice_keywords=False, voice_format="mp3")
    fake = FakeGoogle((200, audio_answer(wav(1.0))))
    done = service.record(conn, alone, service.load_item(conn, "word", word_id), TODAY, opener=fake)
    body = fake.requests[0]["body"]
    assert body["input"][0]["content"][0]["text"] == "Un KOT enorme balla!"
    assert body["response_format"]["mime_type"] == "audio/mp3"
    assert done.keywords == 0 and done.clips is None
    # Fresh for these settings, stale once the keywords are on (they are not in it).
    assert service.word_urls(conn, alone, db.cards_for_day(conn, TODAY))
    assert not service.word_urls(conn, voiced, db.cards_for_day(conn, TODAY))
    conn.close()


def test_clips_are_stored_and_given_in_the_card_and_by_the_voice_api(voiced):
    word_id = seed_chain(voiced)
    client, jobs = make_client(voiced, FakeGoogle((200, audio_answer(cuttable(3)))))
    with client:
        assert client.get(f"/api/polish/day/{TODAY}").json()["cards"][0]["voice_clips"] is None
        client.post("/api/voice", json={"kind": "word", "id": word_id})
        jobs.wait(10)
        got = client.get("/api/voice", params={"kind": "word", "id": word_id}).json()
        assert got["state"] == "ready" and got["clips"] is not None
        assert set(got["clips"]) == {"keywords", "word", "story_at"} and len(got["clips"]["keywords"]) == 3
        assert client.post("/api/voice", json={"kind": "word", "id": word_id}).json() == got
        page_card = client.get(f"/api/polish/day/{TODAY}").json()["cards"][0]
        assert page_card["voice_url"] == got["url"] and page_card["voice_clips"] == got["clips"]
        row = service.get_track(client.app.state.conn, "word", str(word_id))
        assert json.loads(row["clips"]) == got["clips"]


def test_a_lesson_records_its_chain_and_first_example_and_gets_clips(voiced):
    client, jobs = make_client(voiced, FakeGoogle((200, audio_answer(cuttable(2)))))
    with client:
        client.post("/api/voice", json={"kind": "grammar", "id": "narzednik-singolare"})
        jobs.wait(10)
        lesson = client.get("/api/grammar").json()["sections"][0]["lessons"][0]
        assert lesson["voice_url"] and len(lesson["voice_clips"]["keywords"]) == 2
        assert client.get("/api/grammar").json()["sections"][0]["lessons"][1]["voice_clips"] is None
    sent = jobs.opener.requests[0]["body"]["input"][0]["content"]
    assert [c["text"] for c in sent[:3]] == ["Emma. <long pause>", "Onda. <long pause>", "Piszę długopisem. <long pause>"]


def test_a_failed_cut_is_still_ready_without_clips(voiced, caplog):
    word_id = seed_chain(voiced)
    client, jobs = make_client(voiced, FakeGoogle((200, audio_answer(cuttable(1)))))  # 1 keyword, not 3
    with client, caplog.at_level(logging.WARNING):
        client.post("/api/voice", json={"kind": "word", "id": word_id})
        jobs.wait(10)
        got = client.get("/api/voice", params={"kind": "word", "id": word_id}).json()
        assert got["state"] == "ready" and got["url"] and got["clips"] is None
        page_card = client.get(f"/api/polish/day/{TODAY}").json()["cards"][0]
        assert page_card["voice_url"] == got["url"] and page_card["voice_clips"] is None
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any(f"word {word_id}" in w and "3 speech regions" in w for w in warnings)
    assert not any("KOT" in w or "Pollo" in w for w in warnings)  # never the text


def test_the_version_bump_makes_story_only_recordings_stale(voiced, monkeypatch):
    word_id = seed_chain(voiced)
    conn = open_db(voiced)
    monkeypatch.setattr(script, "SCRIPT_VERSION", "1")
    service.record(conn, voiced, service.load_item(conn, "word", word_id), TODAY,
                   opener=FakeGoogle((200, audio_answer(cuttable(3)))))
    assert service.word_urls(conn, voiced, db.cards_for_day(conn, TODAY))
    monkeypatch.setattr(script, "SCRIPT_VERSION", "2")
    assert service.word_urls(conn, voiced, db.cards_for_day(conn, TODAY)) == {}
    assert [i.item_id for i in service.waiting(conn, voiced, kind="word")] == [str(word_id)]
    conn.close()


def test_a_changed_chain_or_word_records_again(voiced):
    word_id = seed_chain(voiced)
    conn = open_db(voiced)
    item = service.load_item(conn, "word", word_id)
    base = service.text_hash(item, "m", "v", service.lead_of(item, voiced))
    assert base != service.text_hash(item, "m", "v", (["POLLO", "bava (drool)", "Ciaone"], "kot"))
    assert base != service.text_hash(item, "m", "v", (item.cartoon_keywords, "kota"))
    assert base != service.text_hash(item, "m", "v", None)
    service.record(conn, voiced, item, TODAY, opener=FakeGoogle((200, audio_answer(cuttable(3)))))
    assert service.word_urls(conn, voiced, db.cards_for_day(conn, TODAY))
    chain = [dict(link) for link in CHAIN]
    chain[2]["keyword"] = "Ciaone"
    db.update_card(conn, word_id, card("kot", scene="Un KOT enorme balla!", sound_parts=chain))
    assert service.word_urls(conn, voiced, db.cards_for_day(conn, TODAY)) == {}
    conn.close()


def test_a_chain_link_without_a_keyword_records_the_story_alone(voiced):
    word_id = seed_chain(voiced, chain=[{"part": "ko", "keyword": "POLLO"}, {"part": "t", "keyword": ""}])
    conn = open_db(voiced)
    item = service.load_item(conn, "word", word_id)
    assert item.cartoon_keywords is None and service.lead_of(item, voiced) is None
    fake = FakeGoogle((200, audio_answer(wav(1.0))))
    assert service.record(conn, voiced, item, TODAY, opener=fake).keywords == 0
    assert fake.requests[0]["body"]["input"][0]["content"][0]["text"] == "Un KOT enorme balla!"
    conn.close()


@pytest.mark.parametrize("unsaid", ["(drool)", "...", "<laugh>", " . "])
def test_a_keyword_with_nothing_to_say_records_the_story_alone(voiced, unsaid):
    # Sent as ". <long pause>" it would hold no speech: one region fewer than the clips expect.
    word_id = seed_chain(voiced, chain=[{"part": "ko", "keyword": unsaid}, {"part": "t", "keyword": "POLLO"}])
    conn = open_db(voiced)
    item = service.load_item(conn, "word", word_id)
    assert item.cartoon_keywords is None and service.lead_of(item, voiced) is None
    fake = FakeGoogle((200, audio_answer(wav(1.0))))
    assert service.record(conn, voiced, item, TODAY, opener=fake).keywords == 0
    assert fake.requests[0]["body"]["input"][0]["content"][0]["text"] == "Un KOT enorme balla!"
    conn.close()


def test_a_word_with_nothing_to_say_records_the_story_alone(voiced):
    item = service.Item("word", "1", "x", "Un gatto.", cartoon_keywords=["POLLO"], cartoon_word="(…)")
    assert service.lead_of(item, voiced) is None
    assert service.lead_of(replace(item, cartoon_word="kot"), voiced) == (["POLLO"], "kot")


def test_the_column_is_added_to_a_database_that_lacks_it(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute(
        "CREATE TABLE voice_tracks (kind TEXT NOT NULL, item_id TEXT NOT NULL, text_hash TEXT, script TEXT, "
        "script_by TEXT, path TEXT, mime TEXT, seconds REAL, voice TEXT, model TEXT, state TEXT, error TEXT, "
        "created_at TEXT, updated_at TEXT, PRIMARY KEY (kind, item_id))"
    )
    old.execute("INSERT INTO voice_tracks (kind, item_id, state) VALUES ('word', '1', 'ready')")
    old.commit()
    old.close()
    conn = db.connect(path)
    assert "clips" in {r["name"] for r in conn.execute("PRAGMA table_info(voice_tracks)")}
    row = conn.execute("SELECT * FROM voice_tracks").fetchone()
    assert row["state"] == "ready" and row["clips"] is None
    conn.close()
    db.connect(path).close()  # a second start adds nothing


def test_the_command_line_says_whether_the_keywords_were_cut(voiced, monkeypatch, capsys):
    good, bad = seed_chain(voiced, "kot"), seed_chain(voiced, "pies")
    conn = open_db(voiced)
    monkeypatch.setattr(urllib.request, "urlopen", FakeGoogle(
        (200, audio_answer(cuttable(3))), (200, audio_answer(wav(2.0))),
    ))
    args = argparse.Namespace(limit=None, kind="word", again=[str(good), str(bad)])
    assert cli.cmd_voice_record(conn, voiced, args) == 0
    out = capsys.readouterr().out
    assert f"word {good} (kot):" in out and "3 keywords + word" in out
    assert f"word {bad} (pies):" in out and "keywords not cut" in out
    assert cli.cmd_voice_status(conn, voiced, argparse.Namespace()) == 0
    out = capsys.readouterr().out
    assert "Recorded: 2" in out and "Keywords not cut (the cartoon uses the device voice): 1" in out
    conn.close()


def test_settings_for_the_keywords_and_the_format(monkeypatch):
    from companion.config import Settings

    for name in ("VOICE_KEYWORDS", "VOICE_FORMAT"):
        monkeypatch.delenv(name, raising=False)
    s = Settings.from_env()
    assert s.voice_keywords and s.voice_format == "wav"
    monkeypatch.setenv("VOICE_KEYWORDS", "off")
    assert not Settings.from_env().voice_keywords


def test_clips_with_the_wrong_number_of_keywords_are_not_given(voiced):
    word_id = seed_chain(voiced)
    conn = open_db(voiced)
    service.record(conn, voiced, service.load_item(conn, "word", word_id), TODAY,
                   opener=FakeGoogle((200, audio_answer(cuttable(3)))))
    conn.execute("UPDATE voice_tracks SET clips = ?", (json.dumps(clips.Clips([(0, 1)], (2, 3), 4).to_json()),))
    voices = service.word_voices(conn, voiced, db.cards_for_day(conn, TODAY))
    assert voices[word_id][1] is None
    conn.close()
