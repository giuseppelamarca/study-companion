"""The Polish job on your Claude plan, through Claude Code.

With POLISH_BACKEND=subscription (the default) the word and picture requests do not use
the Messages API and the API key. They go through the Claude Agent SDK, which starts the
Claude Code program bundled with it, and Claude Code signs in with CLAUDE_CODE_OAUTH_TOKEN:
a long-lived token for your Claude plan, made once with `claude setup-token`. The requests
then count against the plan's usage limits, like any other Claude Code agent on the mini
PC, instead of being billed to the API account.

Each request is one turn with no tools: a fixed system prompt, the request, and a JSON
schema for the answer (structured output, `output_format`). The answer arrives already
parsed in `ResultMessage.structured_output`.

Compare pipeline.py and art.py, which do the same over the Messages API by hand.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from .. import costs
from ..config import Settings

log = logging.getLogger(__name__)

TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"


class SubscriptionError(RuntimeError):
    """Claude Code cannot work at all right now (no login, limit reached, ...). Stops the job."""


class AnswerError(RuntimeError):
    """This one request failed (declined, no usable answer). Other requests may still work."""


@dataclass
class Answer:
    data: Any
    # What the same tokens would cost on the API. The plan bills nothing per request; the
    # figure goes in the cost log so the daily cap still guards against runaway jobs.
    cost_usd: float
    model: str
    usage: dict[str, Any] = field(default_factory=dict)


ERROR_HINTS = {
    "authentication_failed": (
        "Claude Code's login was rejected. Make a new token with `claude setup-token` "
        f"and put it in {TOKEN_ENV} in .env."
    ),
    "billing_error": "The Claude plan has no usage available.",
    "rate_limit": "The Claude plan's usage limit is reached for now. Try again later.",
    "server_error": "Claude had a server error. Try again later.",
    "invalid_request": "Claude rejected the request.",
}
# The SDK retries failed calls by itself with growing pauses. That helps with a busy
# server, not with a bad token or a plan limit that lasts hours, so for those we stop.
NOT_WORTH_RETRYING = ("authentication_failed", "billing_error", "rate_limit")


def work_dir(settings: Settings) -> Any:
    return settings.data_dir / "polish-claude"


def options(settings: Settings, *, system_prompt: str, schema: dict, model: str, effort: str) -> Any:
    from claude_agent_sdk import ClaudeAgentOptions

    workdir = work_dir(settings)
    return ClaudeAgentOptions(
        system_prompt=system_prompt,  # replaces Claude Code's own system prompt entirely
        model=model,
        effort=effort,
        tools=[],  # it only writes an answer: no files, no commands, no web
        permission_mode="dontAsk",
        setting_sources=[],  # no CLAUDE.md, settings or skills from this machine
        cwd=str(workdir),
        max_turns=3,
        output_format={"type": "json_schema", "schema": schema},
        extra_args={"no-session-persistence": None},  # one-off requests: keep no transcripts
        env={
            "CLAUDE_CONFIG_DIR": str((workdir / "config").resolve()),
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            # An API key in the environment wins over the plan's token and would bill the
            # API account, so Claude Code must not see it. (ask() also checks.)
            "ANTHROPIC_API_KEY": "",
        },
    )


def ask(
    settings: Settings,
    *,
    system_prompt: str,
    prompt: str,
    schema: dict,
    model: str,
    effort: str,
    query: Callable[..., Any] | None = None,
) -> Answer:
    """One request on the Claude plan. Raises SubscriptionError or AnswerError."""
    if not os.environ.get(TOKEN_ENV):
        raise SubscriptionError(
            f"POLISH_BACKEND is 'subscription' but {TOKEN_ENV} is not set. Make a token with "
            "`claude setup-token` and add it to .env, or set POLISH_BACKEND=api."
        )
    workdir = work_dir(settings)
    (workdir / "config").mkdir(parents=True, exist_ok=True)
    opts = options(settings, system_prompt=system_prompt, schema=schema, model=model, effort=effort)
    # The CLI and the web page's worker thread have no event loop running, so this is safe.
    return asyncio.run(_ask(prompt, opts, model, query))


async def _ask(prompt: str, opts: Any, model: str, query: Callable[..., Any] | None) -> Answer:
    from claude_agent_sdk import (
        AssistantMessage,
        ClaudeSDKError,
        CLINotFoundError,
        ResultMessage,
        SystemMessage,
    )

    if query is None:
        from claude_agent_sdk import query

    result: Any = None
    api_error: str | None = None
    stream = query(prompt=prompt, options=opts)
    try:
        async for message in stream:
            if isinstance(message, SystemMessage) and message.subtype == "init":
                source = message.data.get("apiKeySource")
                if source not in (None, "none"):
                    raise SubscriptionError(
                        f"Claude Code would use {source} instead of the Claude plan, so the "
                        "request was stopped. Remove the API key from Claude Code's "
                        "environment or set POLISH_BACKEND=api."
                    )
            elif isinstance(message, SystemMessage) and message.subtype == "api_retry":
                api_error = message.data.get("error") or api_error
                log.warning("Claude call failed (%s), attempt %s", api_error, message.data.get("attempt"))
                if api_error in NOT_WORTH_RETRYING:
                    raise SubscriptionError(ERROR_HINTS[api_error])
            elif isinstance(message, AssistantMessage) and message.error:
                api_error = message.error
            elif isinstance(message, ResultMessage):
                result = message
    except CLINotFoundError as exc:
        raise SubscriptionError("The Agent SDK's Claude Code program is missing on the server.") from exc
    except ClaudeSDKError as exc:
        log.exception("Agent SDK failure")
        raise SubscriptionError(
            ERROR_HINTS.get(api_error or "") or f"Claude Code stopped unexpectedly: {exc}"
        ) from exc
    finally:
        await stream.aclose()  # also stops the subprocess when we left the loop early

    if result is None:
        raise SubscriptionError("Claude Code ended without a result.")
    if result.stop_reason == "refusal":
        raise AnswerError("Claude declined this request.")
    if result.is_error or result.subtype != "success":
        log.error(
            "Claude Code request failed: subtype=%s terminal_reason=%s api_error=%s errors=%s",
            result.subtype, result.terminal_reason, api_error, result.errors,
        )
        if api_error in ERROR_HINTS:
            raise SubscriptionError(ERROR_HINTS[api_error])
        raise AnswerError(f"Claude Code could not finish ({result.terminal_reason or result.subtype}).")
    if result.structured_output is None:
        raise AnswerError("Claude Code returned no structured answer.")

    # Claude Code may use a small model on the side; report the one we asked for if used.
    used = list((result.model_usage or {}).keys())
    return Answer(
        data=result.structured_output,
        cost_usd=float(result.total_cost_usd or 0.0),
        model=model if model in used or not used else used[0],
        usage=result.usage or {},
    )


def record(conn: sqlite3.Connection, *, day: date, job: str, answer: Answer) -> float:
    """Log a plan request in the cost log (marked as such) and return its API-equivalent cost."""
    usage = answer.usage
    costs.record_amount(
        conn,
        day=day,
        job=job,
        model=costs.plan_model(answer.model),
        cost_usd=answer.cost_usd,
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        cache_read_tokens=int(usage.get("cache_read_input_tokens") or 0),
        cache_write_tokens=int(usage.get("cache_creation_input_tokens") or 0),
    )
    return answer.cost_usd
