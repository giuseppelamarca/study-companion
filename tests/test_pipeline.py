from __future__ import annotations

from dataclasses import replace

import pytest

from companion import costs, db
from companion.polish import pipeline

from conftest import TODAY, FakeClient, card, response, text, tool_use


def test_saves_cards_and_stops_without_an_extra_call(conn, settings):
    db.set_words_per_day(conn, 3)
    client = FakeClient(
        [response([tool_use(f"t{i}", card(w)) for i, w in enumerate(["kot", "pies", "dom"])])]
    )

    result = pipeline.run_daily(conn, client, settings, TODAY)

    assert result.saved == ["kot", "pies", "dom"]
    assert result.api_calls == 1
    assert [r["polish"] for r in db.cards_for_day(conn, TODAY)] == ["kot", "pies", "dom"]
    request = client.requests[0]
    assert request["model"] == "claude-opus-5-5"
    assert request["fallbacks"] == "default"
    assert request["betas"] == [pipeline.FALLBACK_BETA]
    assert request["output_config"] == {"effort": "medium"}
    assert request["tools"][0]["strict"] is True
    assert "tool_choice" not in request  # forced tool use is rejected by this model
    assert "Save 3 new Polish word cards" in request["messages"][0]["content"]
    assert "Italian, English" in request["messages"][0]["content"]
    assert "The learner's level is A2" in request["messages"][0]["content"]
    assert db.get_word(conn, "kot")["sound_alike"] == "kot-ish"


def test_known_words_are_listed_and_duplicates_are_rejected(conn, settings):
    db.set_words_per_day(conn, 2)
    db.import_known_words(conn, ["Kot", "  ja "], TODAY)
    client = FakeClient(
        [
            response([tool_use("t1", card("kot")), tool_use("t2", card("pies"))]),
            response([tool_use("t3", card("dom"))]),
        ]
    )

    result = pipeline.run_daily(conn, client, settings, TODAY)

    assert result.saved == ["pies", "dom"]
    assert "ja, kot" in client.requests[0]["messages"][0]["content"]
    # Second request = first request + the assistant turn + ONE user message with both results.
    second = client.requests[1]["messages"]
    assert [m["role"] for m in second] == ["user", "assistant", "user"]
    results = second[2]["content"]
    assert [r["tool_use_id"] for r in results] == ["t1", "t2"]
    assert [r["is_error"] for r in results] == [True, False]
    assert "already in the learner's word list" in results[0]["content"]


def test_invalid_card_is_returned_as_a_tool_error(conn, settings):
    db.set_words_per_day(conn, 1)
    client = FakeClient(
        [
            response([tool_use("t1", card("kot", sound_parts=[{"part": "ko", "keyword": "cocco"}]))]),
            response([tool_use("t2", card("kot"))]),
        ]
    )

    result = pipeline.run_daily(conn, client, settings, TODAY)

    assert result.saved == ["kot"]
    first_result = client.requests[1]["messages"][2]["content"][0]
    assert first_result["is_error"] is True
    assert "sound_parts must spell the whole word" in first_result["content"]


def test_asks_again_when_claude_stops_early(conn, settings):
    db.set_words_per_day(conn, 2)
    client = FakeClient(
        [
            response([tool_use("t1", card("kot"))]),
            response([text("Done!")], stop_reason="end_turn"),
            response([tool_use("t2", card("pies"))]),
        ]
    )

    result = pipeline.run_daily(conn, client, settings, TODAY)

    assert result.saved == ["kot", "pies"]
    nudge = client.requests[2]["messages"][-1]
    assert nudge["role"] == "user"
    assert "1 of 2 cards are saved" in nudge["content"]


def test_extra_calls_beyond_the_target_are_not_saved(conn, settings):
    db.set_words_per_day(conn, 1)
    client = FakeClient([response([tool_use("t1", card("kot")), tool_use("t2", card("pies"))])])

    result = pipeline.run_daily(conn, client, settings, TODAY)

    assert result.saved == ["kot"]
    assert not db.is_known(conn, "pies")


def test_second_run_on_the_same_day_is_skipped_and_a_partial_day_is_topped_up(conn, settings):
    db.set_words_per_day(conn, 2)
    first = FakeClient([response([tool_use("t1", card("kot")), tool_use("t2", card("pies"))])])
    pipeline.run_daily(conn, first, settings, TODAY)

    skipped = pipeline.run_daily(conn, FakeClient([]), settings, TODAY)
    assert skipped.skipped

    db.set_words_per_day(conn, 3)
    top_up = FakeClient([response([tool_use("t3", card("dom"))])])
    result = pipeline.run_daily(conn, top_up, settings, TODAY)
    assert result.saved == ["dom"]
    assert "Save 1 new Polish word card for today" in top_up.requests[0]["messages"][0]["content"]

    extra = FakeClient([response([tool_use("t4", card("okno"))])])
    assert pipeline.run_daily(conn, extra, settings, TODAY, extra=1).saved == ["okno"]


def test_budget_cap_stops_before_any_api_call(conn, settings):
    conn.execute(
        "INSERT INTO usage_log (ts, day, job, model, input_tokens, output_tokens, "
        "cache_read_tokens, cache_write_tokens, cost_usd) VALUES ('t', ?, 'x', 'm', 0, 0, 0, 0, 1.0)",
        (TODAY.isoformat(),),
    )
    client = FakeClient([])

    with pytest.raises(costs.BudgetExceeded):
        pipeline.run_daily(conn, client, settings, TODAY)
    assert client.requests == []


def test_refusal_and_truncation_raise_and_are_still_logged(conn, settings):
    for stop_reason in ("refusal", "max_tokens"):
        client = FakeClient([response([], stop_reason=stop_reason)])
        with pytest.raises(pipeline.PipelineError):
            pipeline.run_daily(conn, client, settings, TODAY)
    assert conn.execute("SELECT COUNT(*) FROM usage_log").fetchone()[0] == 2


def test_turn_limit(conn, settings):
    db.set_words_per_day(conn, 1)
    db.import_known_words(conn, ["kot"], TODAY)
    client = FakeClient(
        [response([tool_use(f"t{i}", card("kot"))]) for i in range(pipeline.MAX_TURNS)]
    )

    with pytest.raises(pipeline.PipelineError, match="turns"):
        pipeline.run_daily(conn, client, settings, TODAY)


def test_fallbacks_off_uses_the_stable_endpoint(conn, settings):
    from dataclasses import replace

    db.set_words_per_day(conn, 1)
    client = FakeClient([response([tool_use("t1", card("kot"))])])
    pipeline.run_daily(conn, client, replace(settings, fallbacks=False), TODAY)

    assert "fallbacks" not in client.requests[0]
    assert "betas" not in client.requests[0]


def test_level_is_sent_and_validated(conn, settings):
    db.set_level(conn, "b2")
    db.set_words_per_day(conn, 1)
    client = FakeClient([response([tool_use("t1", card("kot"))])])
    pipeline.run_daily(conn, client, settings, TODAY)
    assert "The learner's level is B2 (upper intermediate" in client.requests[0]["messages"][0]["content"]
    with pytest.raises(ValueError):
        db.set_level(conn, "Z9")
    assert db.get_level(conn) == "B2"


def test_cards_remember_the_language_of_their_story(conn, settings):
    db.set_words_per_day(conn, 1)
    client = FakeClient([response([tool_use("t1", card("kot"))])])
    pipeline.run_daily(conn, client, replace(settings, translation_language="Italian"), TODAY)
    assert db.get_word(conn, "kot")["story_language"] == "Italian"


# ---------- the story rules and the keywords already in use ----------

def flat(prompt: str) -> str:
    return " ".join(prompt.split())


def test_the_prompt_asks_for_one_scene_with_a_punchline_and_keeps_the_hard_rules():
    base = flat(pipeline.BASE_PROMPT)
    # The new story rules: one figure, no relay, the picture is the meaning, a punchline.
    for rule in (
        "ONE absurd picture with a punchline",
        "one central figure or machine",
        "something it is, wears, eats, rides, holds or does",
        "No relay",
        "describing the picture must be saying the translation",
        "Never a polite ending",
        "No pun that needs explaining, nothing crude",
        "everyday word the learner knows instantly",
        "Never a rare, literary, technical, regional or foreign word",
        "give the same chunk a different keyword",
        "same prefix or root with the same meaning",
    ):
        assert rule in base, rule
    # The relay wording of the old rules is gone.
    assert "causing, carrying or crashing into the next" not in base
    # The hard rules are all still there.
    for rule in (
        "the server checks that the parts spell the whole word",
        "Use one to four chunks",
        "the keywords in the same order as their chunks",
        "every keyword in CAPITALS",
        "Two or three short sentences",
        "Give each word in its dictionary form",
    ):
        assert rule in base, rule
    assert pipeline.SYSTEM_PROMPT.startswith(pipeline.BASE_PROMPT)
    assert "save_word_card tool" in pipeline.SYSTEM_PROMPT
    assert pipeline.PLAN_SYSTEM_PROMPT.startswith(pipeline.BASE_PROMPT)
    assert "requested JSON format" in pipeline.PLAN_SYSTEM_PROMPT


def test_the_good_example_follows_its_own_rules():
    base = flat(pipeline.BASE_PROMPT)
    good = base.split('Good, leniwy', 1)[1].split('"')[1]
    keywords = ["LEONE", "NIDO", "VINO"]
    assert [good.index(k) for k in keywords] == sorted(good.index(k) for k in keywords)
    assert "pigr" not in good  # the meaning is shown, not said
    bad = base.split("Bad, same word", 1)[1].split('"')[1]
    assert all(k in bad for k in keywords)


def chained(conn, word, *pairs, day=TODAY):
    parts = [{"part": p, "keyword": k} for p, k in pairs]
    db.add_card(conn, card(word, sound_parts=parts, sound_alike=""), day)


def test_used_keywords_come_from_the_stored_chains(conn):
    chained(conn, "uparty", ("u", "Uva"), ("par", "PARTITA"), ("ty", "TÈ"))
    chained(conn, "upadek", ("u", "UVA"), ("pa", "PALLA"), ("dek", "DECK"))
    chained(conn, "przekonać", ("prze", "PRESE"), ("ko", "COCCO"), ("nać", "NACHOS"))
    db.import_known_words(conn, ["dom"], TODAY)  # an imported word has no chain
    old = card("kot")
    old.pop("sound_parts")
    db.add_card(conn, old, TODAY)  # nor has a card from before the chain

    used = pipeline.used_keywords(conn)

    # One entry per chunk and keyword, naming every card that uses it (newest first),
    # sorted by chunk; keywords are compared in capitals.
    assert used == [
        "dek = DECK (upadek)", "ko = COCCO (przekonać)", "nać = NACHOS (przekonać)",
        "pa = PALLA (upadek)", "par = PARTITA (uparty)", "prze = PRESE (przekonać)",
        "ty = TÈ (uparty)", "u = UVA (upadek, uparty)",
    ]
    assert not any("kot" in u or "dom" in u for u in used)


def test_used_keywords_are_capped_keeping_the_newest_cards(conn, monkeypatch):
    monkeypatch.setattr(pipeline, "MAX_USED_KEYWORDS", 2)
    chained(conn, "stary", ("sta", "STALLA"), ("ry", "RISO"), day=TODAY.replace(day=1))
    chained(conn, "nowy", ("no", "NONNA"), ("wy", "VINO"))
    assert pipeline.used_keywords(conn) == ["no = NONNA (nowy)", "wy = VINO (nowy)"]


def test_used_keywords_leave_out_the_cards_being_remade(conn):
    chained(conn, "uparty", ("u", "UVA"), ("par", "PARTITA"), ("ty", "TÈ"))
    chained(conn, "upadek", ("u", "UVA"), ("pa", "PALLA"), ("dek", "DECK"))
    used = pipeline.used_keywords(conn, exclude={"Uparty"})
    assert "u = UVA (upadek)" in used and not any("uparty" in u for u in used)


def test_the_request_lists_used_keywords_and_nothing_else_changes(settings):
    plain = pipeline.build_request(2, ["kot"], settings, "B2")
    assert pipeline.build_request(2, ["kot"], settings, "B2", None, []) == plain
    used = ["u = UVA (upadek)", "pa = PALLA (upadek)"]
    with_used = pipeline.build_request(2, ["kot"], settings, "B2", None, used)
    assert with_used == plain + "\n\n" + pipeline.used_keywords_note(used)
    assert "u = UVA (upadek); pa = PALLA (upadek)" in with_used
    assert "Keywords other cards already use" not in plain


def test_the_daily_request_carries_the_keywords_in_use(conn, settings):
    chained(conn, "upadek", ("u", "UVA"), ("pa", "PALLA"), ("dek", "DECK"))
    db.set_words_per_day(conn, 1)
    client = FakeClient([response([tool_use("t1", card("kot"))])])
    pipeline.run_daily(conn, client, settings, TODAY.replace(day=8))
    sent = client.requests[0]["messages"][0]["content"]
    assert "Keywords other cards already use" in sent and "u = UVA (upadek)" in sent


def test_a_remade_card_may_keep_its_own_keywords_but_not_the_others(conn, settings):
    import json

    chained(conn, "uparty", ("u", "UVA"), ("par", "PARTITA"), ("ty", "TÈ"))
    chained(conn, "upadek", ("u", "UVA"), ("pa", "PALLA"), ("dek", "DECK"))
    new = card("uparty", sound_alike="", sound_parts=[{"part": "u", "keyword": "UOVO"}, {"part": "party", "keyword": "PARTY"}])
    client = FakeClient([response([text(json.dumps({"cards": [new]}))], stop_reason="end_turn")])

    assert pipeline.remake_cards(conn, client, settings, ["uparty"], TODAY).remade == ["uparty"]

    prompt = client.requests[0]["messages"][0]["content"]
    note = prompt.split("Keywords other cards already use", 1)[1]
    assert "u = UVA (upadek)" in note and "uparty" not in note and "PARTITA" not in note
    # The new card's keywords now count for the next words.
    assert "u = UOVO (uparty)" in pipeline.used_keywords(conn)
