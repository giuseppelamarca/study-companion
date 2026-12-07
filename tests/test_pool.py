"""The word pool (the daily job takes its words from it) and remaking existing cards."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from companion import costs, db
from companion.polish import content, pipeline, subscription

from conftest import TODAY, FakeClient, card, response, text, tool_use
from test_subscription import ScriptedAsk, plan  # noqa: F401  (plan is a fixture)

POOL = [
    {"polish": "wyzwanie", "translation": "sfida", "part_of_speech": "noun", "level": "B2"},
    {"polish": "łatwy", "translation": "facile", "part_of_speech": "adjective", "level": "B1"},
    {"polish": "zaprzeczać", "translation": "negare", "part_of_speech": "verb", "level": "B2"},
    {"polish": "rozsądny", "translation": "ragionevole", "part_of_speech": "adjective", "level": "B2"},
]


@pytest.fixture
def pool(conn, monkeypatch):
    monkeypatch.setattr(content, "load_pool", lambda *a, **k: [dict(w) for w in POOL])
    db.set_level(conn, "B2")
    return conn


def test_pool_files_are_checked_and_mixed_by_theme(tmp_path):
    def write(name, words):
        (tmp_path / name).write_text(json.dumps(words), encoding="utf-8")

    def word(polish, level="B2"):
        return {"polish": polish, "translation": "x", "part_of_speech": "noun", "level": level}

    write("b2-01-lavoro.json", [word("umowa"), word("zysk"), word("strata")])
    write("b2-02-legge.json", [word("ustawa"), word("zysk"), word("Sąd"), word("wyrok", "B1")])
    write("b1-01-casa.json", [word("czynsz", "B1")])
    problems = " | ".join(content.check_all(tmp_path / "none", tmp_path))
    assert "'zysk' is a duplicate (also in b2-01-lavoro.json)" in problems
    assert "lower-case dictionary form" in problems and "must have level B2" in problems
    # Levels in order; inside a level the files take turns; bad and repeated entries are skipped.
    assert [w["polish"] for w in content.load_pool(tmp_path)] == [
        "czynsz", "umowa", "ustawa", "zysk", "strata", "wyrok",
    ]
    bad = "; ".join(content.check_pool_entry({"polish": "biec szybko bardzo daleko stąd", "translation": ""}))
    assert "'polish' must be" in bad and "'translation'" in bad and "'part_of_speech'" in bad


def test_the_pool_gives_the_next_words_at_the_learners_level(pool):
    db.add_card(pool, card("wyzwanie"), TODAY)
    assert [w["polish"] for w in pipeline.pick_from_pool(pool, 5)] == ["zaprzeczać", "rozsądny"]
    db.set_level(pool, "B1")
    assert [w["polish"] for w in pipeline.pick_from_pool(pool, 5)] == ["łatwy"]
    db.set_level(pool, "C1")
    assert pipeline.pick_from_pool(pool, 5) == []


def test_daily_words_come_from_the_pool_and_nothing_else_is_accepted(pool, plan, monkeypatch):
    db.set_words_per_day(pool, 2)
    fake = ScriptedAsk(
        {"cards": [card("kot"), card("wyzwanie")]},  # kot was not asked for
        {"cards": [card("zaprzeczać")]},
    )
    monkeypatch.setattr(subscription, "ask", fake)

    result = pipeline.run_daily(pool, None, plan, TODAY)

    assert result.saved == ["wyzwanie", "zaprzeczać"]
    first, second = fake.calls
    assert "exactly these words" in first["prompt"]
    assert "- wyzwanie (noun): sfida" in first["prompt"] and "- zaprzeczać (verb): negare" in first["prompt"]
    assert "rozsądny" not in first["prompt"]  # only as many as today needs
    assert "'kot' is not one of the words you were given" in second["prompt"]
    assert "- zaprzeczać (verb): negare" in second["prompt"] and "wyzwanie (noun)" not in second["prompt"]
    assert db.get_word(pool, "kot") is None


def test_when_the_pool_runs_short_claude_chooses_the_rest(pool, settings):
    db.set_words_per_day(pool, 4)
    client = FakeClient(
        [response([tool_use(f"t{i}", card(w)) for i, w in enumerate(["wyzwanie", "zaprzeczać", "rozsądny", "kot"])])]
    )
    result = pipeline.run_daily(pool, client, settings, TODAY)
    assert result.saved == ["wyzwanie", "zaprzeczać", "rozsądny", "kot"]
    request = client.requests[0]["messages"][0]["content"]
    assert "exactly these words" in request and "Choose the remaining 1 yourself." in request


def test_on_the_api_only_pool_words_are_saved(pool, settings):
    db.set_words_per_day(pool, 1)
    client = FakeClient(
        [
            response([tool_use("t1", card("kot"))]),
            response([tool_use("t2", card("wyzwanie"))]),
        ]
    )
    assert pipeline.run_daily(pool, client, settings, TODAY).saved == ["wyzwanie"]
    refused = client.requests[1]["messages"][2]["content"][0]
    assert refused["is_error"] is True and "not one of the words you were given" in refused["content"]


def old_card(conn, word="uparty"):
    old = card(word, translation="stubborn", scene="An old English story.")
    old.pop("sound_parts")
    db.add_card(conn, old, TODAY)
    conn.execute(
        "UPDATE words SET image_path = 'polish/1.svg', image_alt = 'old', box = 3, "
        "due_on = '2026-12-20', last_mark = 'knew' WHERE polish = ?",
        (word,),
    )
    conn.commit()


NEW = dict(
    translation="testardo",
    scene="Una UPUPA entra in un PARTY e non vuole più uscire.",
    sound_alike="",
    sound_parts=[{"part": "u", "keyword": "UPUPA"}, {"part": "par", "keyword": "PARTY"}, {"part": "ty", "keyword": "TIGRE"}],
)


def test_remake_replaces_the_text_and_keeps_the_progress(conn, plan, monkeypatch):
    old_card(conn)
    old_card(conn, "obawa")
    fake = ScriptedAsk(
        {"cards": [card("uparty", **NEW), card("obawa", sound_parts=[{"part": "o", "keyword": "ORO"}]), card("kot")]},
        {"cards": []},
    )
    monkeypatch.setattr(subscription, "ask", fake)

    result = pipeline.remake_cards(conn, None, replace(plan, translation_language="Italian"), ["Uparty", "obawa", "nie-ma"], TODAY)

    assert result.remade == ["uparty"]
    assert set(result.failed) == {"obawa", "nie-ma"} and "two tries" in result.failed["obawa"]
    row = db.get_word(conn, "uparty")
    assert row["translation"] == "testardo" and row["sound_alike"] == "UPUPA + PARTY + TIGRE"
    assert json.loads(row["sound_parts"])[1] == {"part": "par", "keyword": "PARTY"}
    assert row["story_language"] == "Italian"
    assert (row["box"], row["due_on"], row["last_mark"], row["added_on"]) == (3, "2026-12-20", "knew", TODAY.isoformat())
    assert row["image_path"] is None and row["image_sound"] is None  # drawn again from the new story
    assert db.get_word(conn, "obawa")["translation"] == "stubborn"  # untouched
    first, second = fake.calls
    assert "- uparty (noun): stubborn" in first["prompt"] and "already studying" in first["prompt"]
    assert "'obawa': invalid card" in second["prompt"] and "uparty" not in second["prompt"].split("rejected")[0]
    assert [r["polish"] for r in db.cards_without_chain(conn)] == ["obawa"]


def test_remake_on_the_api_uses_structured_output_and_the_budget(conn, settings):
    old_card(conn)
    answer = response([text(json.dumps({"cards": [card("uparty", **NEW)]}))], stop_reason="end_turn")
    client = FakeClient([answer])

    assert pipeline.remake_cards(conn, client, settings, ["uparty"], TODAY).remade == ["uparty"]

    request = client.requests[0]
    assert request["output_config"]["format"]["schema"]["properties"]["cards"]["type"] == "array"
    assert "tools" not in request and request["system"] == pipeline.PLAN_SYSTEM_PROMPT
    assert [r["job"] for r in conn.execute("SELECT job FROM usage_log")] == ["polish-remake"]
    costs.record_amount(conn, day=TODAY, job="x", model="m", cost_usd=5)
    with pytest.raises(costs.BudgetExceeded):
        pipeline.remake_cards(conn, FakeClient([]), settings, ["uparty"], TODAY)


def test_a_pool_word_that_cannot_be_saved_does_not_block_the_daily_job(pool, plan, monkeypatch):
    db.set_words_per_day(pool, 1)
    bad = card("wyzwanie", sound_parts=[{"part": "wy", "keyword": "VINO"}])  # leaves sounds out
    fake = ScriptedAsk({"cards": [bad]}, {"cards": [bad]}, {"cards": [card("zaprzeczać")]})
    monkeypatch.setattr(subscription, "ask", fake)

    result = pipeline.run_daily(pool, None, plan, TODAY)

    # Two tries for wyzwanie, then the next pool word takes its place in the same run.
    assert result.saved == ["zaprzeczać"]
    assert "- wyzwanie (noun)" in fake.calls[1]["prompt"] and "- wyzwanie (noun)" not in fake.calls[2]["prompt"]
    assert pipeline.pool_failures(pool) == {"wyzwanie": 1}
    assert [w["polish"] for w in pipeline.pick_from_pool(pool, 2)] == ["wyzwanie", "rozsądny"]  # one more chance
    pipeline.note_pool_failures(pool, ["wyzwanie"])
    assert [w["polish"] for w in pipeline.pick_from_pool(pool, 2)] == ["rozsądny"]  # then passed over


def test_remake_says_why_a_card_for_another_form_was_dropped(conn, plan, monkeypatch):
    old_card(conn, "wahać się")
    other = card("wahać", sound_parts=[{"part": "wa", "keyword": "VACCA"}, {"part": "hać", "keyword": "ACCIUGA"}])
    fake = ScriptedAsk({"cards": [other]}, {"cards": []})
    monkeypatch.setattr(subscription, "ask", fake)
    result = pipeline.remake_cards(conn, None, plan, ["wahać się"], TODAY)
    assert result.remade == [] and "wahać się" in result.failed
    assert "'wahać' is not one of the words asked for" in fake.calls[1]["prompt"]
