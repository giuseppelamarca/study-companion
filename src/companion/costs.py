"""Cost guard: log every API call and stop jobs once today's spend reaches the cap.

The figures are an estimate from the token counts each response reports. The Claude
Console is the source of truth for billing; check PRICES_PER_MTOK against the pricing
page when you change model.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Price:
    """USD per million tokens."""

    input: float
    output: float
    cache_read: float
    cache_write: float  # 5-minute cache entries; 1-hour entries cost 2x input instead


PRICES_PER_MTOK: dict[str, Price] = {
    "claude-fable-5-2": Price(input=8.00, output=40.00, cache_read=0.20, cache_write=10.00),
    "claude-opus-5-5": Price(input=4.00, output=20.00, cache_read=0.20, cache_write=5.00),
    "claude-sonnet-5-5": Price(input=2.00, output=10.00, cache_read=0.10, cache_write=2.50),
    "claude-haiku-5-5": Price(input=0.10, output=0.50, cache_read=0.01, cache_write=0.125),
    # Models a declined request can be retried on when CLAUDE_FALLBACKS=on.
    "claude-opus-5": Price(input=5.00, output=25.00, cache_read=0.50, cache_write=6.25),
    "claude-opus-4-8": Price(input=5.00, output=25.00, cache_read=0.50, cache_write=6.25),
}


# Requests on the Claude plan are logged with this mark after the model name. Their cost is
# only what the same tokens would cost on the API: the plan bills nothing per request (the
# worst case is reaching the plan's usage limit), so they never count toward the cap.
PLAN_MARK = " (plan)"
_NOT_PLAN = "model NOT LIKE '%" + PLAN_MARK + "'"


def plan_model(model: str) -> str:
    return f"{model}{PLAN_MARK}"


class BudgetExceeded(RuntimeError):
    """Today's spend on the API key has reached the daily cap."""


def estimate_cost(model: str, usage: Any, fallback_model: str | None = None) -> float:
    """Price one response's `usage` block. Thinking tokens are part of output_tokens."""
    price = PRICES_PER_MTOK.get(model) or PRICES_PER_MTOK.get(fallback_model or "")
    if price is None:
        # Unknown model: charge the most expensive rate we know so the cap errs on the safe side.
        price = max(PRICES_PER_MTOK.values(), key=lambda p: p.output)
        log.warning("No price for model %r; using the highest known rate for the cost log", model)
    return (
        (usage.input_tokens or 0) * price.input
        + (usage.output_tokens or 0) * price.output
        + (getattr(usage, "cache_read_input_tokens", 0) or 0) * price.cache_read
        + (getattr(usage, "cache_creation_input_tokens", 0) or 0) * price.cache_write
    ) / 1_000_000


def spent_on(conn: sqlite3.Connection, day: date) -> float:
    """Money spent on the API key that day. Requests on the Claude plan are not included."""
    row = conn.execute(
        f"SELECT COALESCE(SUM(cost_usd), 0) AS total FROM usage_log WHERE day = ? AND {_NOT_PLAN}",
        (day.isoformat(),),
    ).fetchone()
    return float(row["total"])


def check_budget(conn: sqlite3.Connection, day: date, daily_budget_usd: float) -> None:
    """Call before every request billed to the API key (not before plan requests).

    Raises BudgetExceeded when the cap is reached.
    """
    spent = spent_on(conn, day)
    if spent >= daily_budget_usd:
        raise BudgetExceeded(
            f"Daily budget reached: ${spent:.4f} spent of ${daily_budget_usd:.2f} on {day}."
        )


def record_usage(
    conn: sqlite3.Connection,
    *,
    day: date,
    job: str,
    requested_model: str,
    response: Any,
) -> float:
    """Log one response's token usage and return its estimated cost in USD."""
    # With fallbacks on, the model that answered can differ from the one requested.
    model = getattr(response, "model", None) or requested_model
    usage = response.usage
    cost = estimate_cost(model, usage, fallback_model=requested_model)
    conn.execute(
        "INSERT INTO usage_log (ts, day, job, model, input_tokens, output_tokens, "
        "cache_read_tokens, cache_write_tokens, cost_usd, request_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            day.isoformat(),
            job,
            model,
            usage.input_tokens or 0,
            usage.output_tokens or 0,
            getattr(usage, "cache_read_input_tokens", 0) or 0,
            getattr(usage, "cache_creation_input_tokens", 0) or 0,
            cost,
            getattr(response, "_request_id", None),
        ),
    )
    conn.commit()
    return cost


def record_amount(
    conn: sqlite3.Connection,
    *,
    day: date,
    job: str,
    model: str,
    cost_usd: float,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> None:
    """Log a cost that was already calculated (the Agent SDK reports one per turn)."""
    conn.execute(
        "INSERT INTO usage_log (ts, day, job, model, input_tokens, output_tokens, "
        "cache_read_tokens, cache_write_tokens, cost_usd) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            day.isoformat(),
            job,
            model,
            input_tokens,
            output_tokens,
            cache_read_tokens,
            cache_write_tokens,
            cost_usd,
        ),
    )
    conn.commit()


def daily_totals(conn: sqlite3.Connection, days: int = 7) -> list[sqlite3.Row]:
    """Per day: API-key calls, tokens and cost, and separately the Claude plan calls."""
    api = f"CASE WHEN {_NOT_PLAN} THEN {{}} ELSE 0 END"
    plan = f"CASE WHEN {_NOT_PLAN} THEN 0 ELSE {{}} END"
    return conn.execute(
        f"SELECT day, SUM({api.format(1)}) AS calls, "
        f"SUM({api.format('input_tokens')}) AS input_tokens, "
        f"SUM({api.format('output_tokens')}) AS output_tokens, "
        f"SUM({api.format('cost_usd')}) AS cost_usd, "
        f"SUM({plan.format(1)}) AS plan_calls, "
        f"SUM({plan.format('cost_usd')}) AS plan_cost_usd "
        "FROM usage_log GROUP BY day ORDER BY day DESC LIMIT ?",
        (days,),
    ).fetchall()
