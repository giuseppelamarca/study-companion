"""The Polish job on the Claude plan: Claude Code is replaced by a scripted message stream."""

from __future__ import annotations

from dataclasses import replace

import pytest
from claude_agent_sdk import ResultMessage, SystemMessage

from companion import costs, db
from companion.config import Settings
from companion.polish import art, pipeline, subscription

from conftest import TODAY, card
from test_art import GOOD_SVG


@pytest.fixture
def plan(settings, monkeypatch):
    monkeypatch.setenv(subscription.TOKEN_ENV, "test-token")
    return replace(settings, polish_backend="subscription")


def init(source="none"):
    return SystemMessage(subtype="init", data={"apiKeySource": source, "model": "claude-opus-5-5"})


def result(data=None, *, stop_reason="end_turn", subtype="success", is_error=False, cost=0.12):
    return ResultMessage(
        subtype=subtype,
        duration_ms=10,
        duration_api_ms=10,
        is_error=is_error,
        num_turns=1,
        session_id="s1",
        stop_reason=stop_reason,
        total_cost_usd=cost,
        usage={"input_tokens": 100, "output_tokens": 2000},
        structured_output=data,
        model_usage={"claude-haiku-5-5": {}, "claude-opus-5-5": {}},
    )


class FakeClaudeCode:
    """Stands in for claude_agent_sdk.query: replays scripted messages, records the calls."""

    def __init__(self, *messages):
        self.messages = list(messages)
        self.calls: list[dict] = []

    def __call__(self, *, prompt, options):
        self.calls.append({"prompt": prompt, "options": options})

        async def stream():
            for message in self.messages:
                yield message

        return stream()


def ask(plan, fake, **kw):
    return subscription.ask(
        plan, system_prompt="SYSTEM", prompt="hello", schema={"type": "object"},
        model="claude-opus-5-5", effort="medium", query=fake, **kw,
    )


def test_ask_returns_the_structured_answer_and_hides_the_api_key(plan):
    fake = FakeClaudeCode(init(), result({"svg": "<svg/>", "alt": "x"}))

    answer = ask(plan, fake)

    assert answer.data == {"svg": "<svg/>", "alt": "x"}
    assert answer.cost_usd == 0.12 and answer.model == "claude-opus-5-5"
    options = fake.calls[0]["options"]
    assert options.system_prompt == "SYSTEM" and options.tools == []
    assert options.output_format == {"type": "json_schema", "schema": {"type": "object"}}
    assert options.env["ANTHROPIC_API_KEY"] == ""
    assert options.extra_args == {"no-session-persistence": None}
    assert options.setting_sources == [] and options.effort == "medium"


def test_ask_needs_the_plan_token(settings, monkeypatch):
    monkeypatch.delenv(subscription.TOKEN_ENV, raising=False)
    with pytest.raises(subscription.SubscriptionError, match="claude setup-token"):
        ask(replace(settings, polish_backend="subscription"), FakeClaudeCode())


def test_ask_refuses_to_run_on_an_api_key(plan):
    fake = FakeClaudeCode(init("ANTHROPIC_API_KEY"), result({"svg": "x"}))
    with pytest.raises(subscription.SubscriptionError, match="instead of the Claude plan"):
        ask(plan, fake)


@pytest.mark.parametrize("error", ["rate_limit", "authentication_failed"])
def test_ask_stops_on_errors_not_worth_waiting_for(plan, error):
    retry = SystemMessage(subtype="api_retry", data={"error": error, "attempt": 1})
    with pytest.raises(subscription.SubscriptionError, match=subscription.ERROR_HINTS[error][:20]):
        ask(plan, FakeClaudeCode(init(), retry, result({})))


def test_refusal_and_missing_answer_fail_only_this_request(plan):
    with pytest.raises(subscription.AnswerError, match="declined"):
        ask(plan, FakeClaudeCode(init(), result(None, stop_reason="refusal")))
    with pytest.raises(subscription.AnswerError, match="no structured answer"):
        ask(plan, FakeClaudeCode(init(), result(None)))
    with pytest.raises(subscription.AnswerError, match="error_max_structured_output_retries"):
        ask(plan, FakeClaudeCode(init(), result(None, subtype="error_max_structured_output_retries", is_error=True)))


class ScriptedAsk:
    """Stands in for subscription.ask at the pipeline level."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[dict] = []

    def __call__(self, settings, **kw):
        self.calls.append(kw)
        item = self.answers.pop(0)
        if isinstance(item, Exception):
            raise item
        return subscription.Answer(data=item, cost_usd=0.05, model="claude-opus-5-5")


def test_words_on_the_plan_retry_rejected_cards(conn, plan, monkeypatch):
    db.set_words_per_day(conn, 3)
    db.import_known_words(conn, ["kot"], TODAY)
    fake = ScriptedAsk(
        {"cards": [card("kot"), card("pies"), card("dom", scene="")]},
        {"cards": [card("ser"), card("chleb")]},
    )
    monkeypatch.setattr(subscription, "ask", fake)

    result = pipeline.run_daily(conn, None, plan, TODAY)

    assert result.saved == ["pies", "ser", "chleb"] and result.api_calls == 2
    first, second = fake.calls
    assert first["system_prompt"] == pipeline.PLAN_SYSTEM_PROMPT
    assert first["schema"]["properties"]["cards"]["items"]["required"][0] == "polish"
    assert "Save 3 new Polish word cards" in first["prompt"]
    assert "Save 2 new Polish word cards" in second["prompt"]
    assert "'kot' is already in the learner's word list" in second["prompt"]
    assert "scene: Value error, must not be empty" in second["prompt"]
    rows = conn.execute("SELECT model, cost_usd FROM usage_log").fetchall()
    assert {r["model"] for r in rows} == {"claude-opus-5-5 (plan)"}
    assert sum(r["cost_usd"] for r in rows) == pytest.approx(0.10)  # logged, for the record
    assert costs.spent_on(conn, TODAY) == 0  # but no money was spent


def test_plan_work_runs_even_when_the_api_money_cap_is_reached(conn, plan, monkeypatch):
    costs.record_amount(conn, day=TODAY, job="study", model="claude-opus-5-5", cost_usd=5.0)
    db.set_words_per_day(conn, 1)
    monkeypatch.setattr(
        subscription, "ask", ScriptedAsk({"cards": [card("pies")]}, {"svg": GOOD_SVG, "alt": "x"})
    )

    assert pipeline.run_daily(conn, None, plan, TODAY).saved == ["pies"]
    assert art.draw_missing(conn, None, plan, TODAY).drawn == ["pies"]

    # The same day on the API path is stopped by the cap.
    with pytest.raises(costs.BudgetExceeded):
        art.draw_card(conn, object(), replace(plan, polish_backend="api"), db.get_word(conn, "pies"), TODAY)


def test_words_on_the_plan_give_up_after_the_round_limit(conn, plan):
    fake = ScriptedAsk(*[{"cards": []}] * pipeline.MAX_PLAN_ROUNDS)
    with pytest.raises(pipeline.PipelineError, match="0 of 5"):
        pipeline.generate_cards_on_plan(conn, plan, TODAY, 5, ask=fake)
    with pytest.raises(pipeline.PipelineError, match="declined"):
        pipeline.generate_cards_on_plan(
            conn, plan, TODAY, 1, ask=ScriptedAsk(subscription.AnswerError("Claude declined this request."))
        )


def test_cartoons_on_the_plan(conn, plan, monkeypatch):
    db.add_card(conn, card("kot"), TODAY)
    db.add_card(conn, card("pies"), TODAY)
    fake = ScriptedAsk(
        {"svg": GOOD_SVG, "alt": "A cat bursts in."},
        subscription.AnswerError("Claude declined this request."),
    )
    monkeypatch.setattr(subscription, "ask", fake)

    result = art.draw_missing(conn, None, plan, TODAY)

    assert result.drawn == ["kot"] and result.failed == {"pies": "Claude declined this request."}
    request = fake.calls[0]
    assert request["system_prompt"] == art.ART_SYSTEM_PROMPT
    assert request["schema"] == art.OUTPUT_FORMAT["schema"]
    assert '1. KOT-ISH  (for the Polish chunk "kot")' in request["prompt"]
    assert "Polish word for the final banner: kot" in request["prompt"]
    assert db.get_word(conn, "kot")["image_alt"] == "A cat bursts in."


def test_plan_failure_stops_the_drawing_run(conn, plan, monkeypatch):
    db.add_card(conn, card("kot"), TODAY)
    db.add_card(conn, card("pies"), TODAY)
    fake = ScriptedAsk(subscription.SubscriptionError("limit reached"))
    monkeypatch.setattr(subscription, "ask", fake)
    with pytest.raises(subscription.SubscriptionError):
        art.draw_missing(conn, None, plan, TODAY)
    assert len(fake.calls) == 1


def test_redraw_replaces_an_existing_picture(conn, plan, monkeypatch):
    db.add_card(conn, card("kot"), TODAY)
    monkeypatch.setattr(subscription, "ask", ScriptedAsk({"svg": GOOD_SVG, "alt": "first"}))
    art.draw_missing(conn, None, plan, TODAY)
    monkeypatch.setattr(subscription, "ask", ScriptedAsk({"svg": GOOD_SVG, "alt": "second"}))

    result = art.redraw(conn, None, plan, ["Kot", "nie-ma"], TODAY)

    assert result.drawn == ["kot"] and "nie-ma" in result.failed
    assert db.get_word(conn, "kot")["image_alt"] == "second"


def test_backend_setting(monkeypatch):
    monkeypatch.delenv("POLISH_BACKEND", raising=False)
    assert Settings.from_env().polish_backend == "subscription"
    monkeypatch.setenv("POLISH_BACKEND", "API")
    assert Settings.from_env().polish_backend == "api"
    monkeypatch.setenv("POLISH_BACKEND", "cloud")
    with pytest.raises(ValueError, match="POLISH_BACKEND"):
        Settings.from_env()
