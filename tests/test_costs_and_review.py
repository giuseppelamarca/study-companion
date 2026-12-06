from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from companion import costs, db
from companion.polish import review

from conftest import TODAY, card, response


def test_cost_estimate_uses_each_token_rate():
    usage = SimpleNamespace(
        input_tokens=1_000_000,
        output_tokens=100_000,
        cache_read_input_tokens=1_000_000,
        cache_creation_input_tokens=1_000_000,
    )
    # 4.00 + 2.00 + 0.20 + 5.00
    assert costs.estimate_cost("claude-opus-5-5", usage) == pytest.approx(11.20)


def test_unknown_model_is_priced_at_the_highest_known_rate():
    usage = SimpleNamespace(input_tokens=0, output_tokens=1_000_000)
    assert costs.estimate_cost("some-new-model", usage) == pytest.approx(40.00)  # Fable's rate


def test_usage_is_logged_under_the_model_that_answered(conn):
    costs.record_usage(
        conn,
        day=TODAY,
        job="polish-daily",
        requested_model="claude-opus-5-5",
        response=response([], model="claude-opus-5", inp=1_000_000, out=0),
    )
    row = conn.execute("SELECT model, cost_usd FROM usage_log").fetchone()
    assert (row["model"], row["cost_usd"]) == ("claude-opus-5", pytest.approx(5.00))
    assert costs.spent_on(conn, TODAY) == pytest.approx(5.00)
    assert costs.spent_on(conn, TODAY + timedelta(days=1)) == 0


def test_plan_requests_are_logged_but_never_count_as_money(conn):
    costs.record_amount(conn, day=TODAY, job="polish-art", model="claude-opus-5-5", cost_usd=0.50)
    for _ in range(3):
        costs.record_amount(
            conn, day=TODAY, job="polish-art", model=costs.plan_model("claude-opus-5-5"),
            cost_usd=2.00, output_tokens=1000,
        )

    assert costs.spent_on(conn, TODAY) == pytest.approx(0.50)
    costs.check_budget(conn, TODAY, 1.00)  # $6 of plan requests do not reach a $1 cap
    (row,) = costs.daily_totals(conn)
    assert (row["calls"], row["cost_usd"], row["output_tokens"]) == (1, pytest.approx(0.50), 0)
    assert (row["plan_calls"], row["plan_cost_usd"]) == (3, pytest.approx(6.00))


def test_review_schedule(conn):
    db.add_card(conn, card("kot"), TODAY)
    tomorrow = TODAY + timedelta(days=1)

    assert review.due_words(conn, TODAY) == []  # new today, not a review yet
    assert [r["polish"] for r in review.due_words(conn, tomorrow)] == ["kot"]

    assert review.mark_word(conn, "Kot", "knew", tomorrow) == tomorrow + timedelta(days=2)
    assert review.mark_word(conn, "kot", "shaky", tomorrow) == tomorrow + timedelta(days=1)
    assert db.get_word(conn, "kot")["box"] == 1
    assert review.mark_word(conn, "kot", "forgot", tomorrow) == tomorrow + timedelta(days=1)
    assert db.get_word(conn, "kot")["box"] == 0

    with pytest.raises(LookupError):
        review.mark_word(conn, "nie-ma", "knew", TODAY)


def test_box_is_capped():
    box, due = review.next_review(review.MAX_BOX, "knew", date(2026, 1, 1))
    assert box == review.MAX_BOX
    assert due == date(2026, 2, 2)


def test_words_per_day_limits(conn):
    assert db.get_words_per_day(conn) == db.DEFAULT_WORDS_PER_DAY
    db.set_words_per_day(conn, 8)
    assert db.get_words_per_day(conn) == 8
    with pytest.raises(ValueError):
        db.set_words_per_day(conn, 0)
    with pytest.raises(ValueError):
        db.set_words_per_day(conn, 21)


def test_normalize_word():
    assert db.normalize_word("  Dzień   Dobry ") == "dzień dobry"
    # NFD "ń" (n + combining acute) and NFC "ń" are the same word.
    assert db.normalize_word("dzień") == db.normalize_word("dzień")
