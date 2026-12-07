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
