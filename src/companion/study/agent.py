"""The study agent, built on the Claude Agent SDK.

Compare this with polish/pipeline.py, where the loop is written by hand. Here the SDK runs
the loop: `query()` starts the bundled Claude Code program as a subprocess, which talks to
the API, keeps the conversation transcript on disk and streams messages back to us. We only
choose the options and read the messages.

One call to `run_turn` is one question and one answer. The conversation carries on across
calls, restarts and computers because every call after the first passes
`resume=<session id>`, and the SDK reloads the transcript it saved under CLAUDE_CONFIG_DIR.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ..config import Settings
from .prompts import SYSTEM_PROMPT

log = logging.getLogger(__name__)


class AgentError(RuntimeError):
    """The turn failed. The message is written for the person using the side panel."""


@dataclass
class TurnResult:
    text: str
    sdk_session_id: str
    # The SDK's own cost estimate for the WHOLE session so far, not just this turn.
    session_cost_usd: float | None
    model: str
    usage: dict[str, Any] = field(default_factory=dict)


class StudyAgent(Protocol):
    async def run_turn(
        self, prompt: str, *, workdir: Path, resume: str | None, model: str, effort: str
    ) -> TurnResult: ...


ERROR_HINTS = {
    "authentication_failed": "The API key was rejected. Check ANTHROPIC_API_KEY on the mini PC.",
    "billing_error": "The API account has no credit left.",
    "rate_limit": "The API is rate limiting requests. Try again in a minute.",
    "invalid_request": "The API rejected the request. The page may be too long.",
    "server_error": "The API had a server error. Try again.",
}

NOT_WORTH_RETRYING = ("authentication_failed", "billing_error")


class SdkStudyAgent:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def options(self, workdir: Path, resume: str | None, model: str, effort: str) -> Any:
        from claude_agent_sdk import ClaudeAgentOptions

        return ClaudeAgentOptions(
            # A plain string replaces Claude Code's own system prompt entirely.
            system_prompt=SYSTEM_PROMPT,
            model=model,
            effort=effort,
            # No built-in tools at all: this agent only reads the text we give it. It cannot
            # touch files, run commands or browse. Tools arrive in a later phase, one by one.
            tools=[],
            # If a tool were ever to need permission, refuse instead of waiting for a person.
            permission_mode="dontAsk",
            # Load no CLAUDE.md, settings or skills from this machine.
            setting_sources=[],
            # Each study session works in its own folder.
            cwd=str(workdir),
            resume=resume,
            max_turns=4,
            env={
                # Keep transcripts in our data folder so sessions survive restarts and
                # container rebuilds. Resume looks them up here.
                "CLAUDE_CONFIG_DIR": str(self.settings.claude_config_dir.resolve()),
                "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            },
        )

    async def run_turn(
        self, prompt: str, *, workdir: Path, resume: str | None, model: str, effort: str
    ) -> TurnResult:
        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeSDKError,
            CLINotFoundError,
            ResultMessage,
            SystemMessage,
            TextBlock,
            query,
        )

        workdir.mkdir(parents=True, exist_ok=True)
        self.settings.claude_config_dir.mkdir(parents=True, exist_ok=True)

        texts: list[str] = []
        api_error: str | None = None
        result: Any = None
        gave_up = False
        # query() yields messages as the agent works: a system "init" message, the
        # assistant's messages, and last a ResultMessage with the outcome and the cost.
        stream = query(prompt=prompt, options=self.options(workdir, resume, model, effort))
        try:
            async for message in stream:
                if isinstance(message, AssistantMessage):
                    if message.error:
                        api_error = message.error
                    texts.extend(b.text for b in message.content if isinstance(b, TextBlock))
                elif isinstance(message, ResultMessage):
                    result = message
                elif isinstance(message, SystemMessage) and message.subtype == "api_retry":
                    # The SDK retries failed API calls by itself, with growing pauses.
                    # That is right for a busy server, pointless for a bad key or an
                    # empty account, so for those we stop waiting.
                    api_error = message.data.get("error") or api_error
                    log.warning("API call failed (%s), attempt %s", api_error, message.data.get("attempt"))
                    if api_error in NOT_WORTH_RETRYING:
                        gave_up = True
                        break
        except CLINotFoundError as exc:
            raise AgentError("The Agent SDK's Claude Code program is missing on the server.") from exc
        except ClaudeSDKError as exc:
            log.exception("Agent SDK failure")
            # An error result raises too; the reason seen on the way explains it best.
            hint = ERROR_HINTS.get(api_error or "") or ERROR_HINTS.get(
                str(getattr(exc, "terminal_reason", "") or "")
            )
            raise AgentError(hint or f"The study agent stopped unexpectedly: {exc}") from exc
        finally:
            await stream.aclose()  # also stops the subprocess when we left the loop early

        if gave_up:
            raise AgentError(ERROR_HINTS[api_error])
        if result is None:
            raise AgentError("The study agent ended without a result.")
        if result.is_error or result.subtype != "success":
            log.error(
                "Agent turn failed: subtype=%s terminal_reason=%s api_error=%s errors=%s",
                result.subtype, result.terminal_reason, api_error, result.errors,
            )
            if result.stop_reason == "refusal":
                raise AgentError("Claude declined to answer this request.")
            raise AgentError(
                ERROR_HINTS.get(api_error or "")
                or f"The study agent could not finish ({result.terminal_reason or result.subtype})."
            )

        text = (result.result or "\n\n".join(texts)).strip()
        if not text:
            raise AgentError("The study agent returned an empty answer.")
        models = list((result.model_usage or {}).keys())
        return TurnResult(
            text=text,
            sdk_session_id=result.session_id,
            session_cost_usd=result.total_cost_usd,
            model=models[0] if models else model,
            usage=result.usage or {},
        )
