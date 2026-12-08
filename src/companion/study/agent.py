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
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ..config import Settings
from ..polish.subscription import TOKEN_ENV
from .prompts import MAP_LABEL_SYSTEM, SYSTEM_PROMPT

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
    # True when the turn ran on the Claude plan: session_cost_usd is then only what the
    # same tokens would cost on the API, nothing is billed per request.
    plan: bool = False


@dataclass
class LabelResult:
    """The answer to a short request outside the conversation (the mind map's keywords)."""

    data: Any  # the structured answer, as the schema asked for it
    cost_usd: float  # this request alone (on the plan: what it would cost on the API)
    model: str
    usage: dict[str, Any] = field(default_factory=dict)
    plan: bool = False


class StudyAgent(Protocol):
    async def run_turn(
        self, prompt: str, *, workdir: Path, resume: str | None, model: str, effort: str
    ) -> TurnResult: ...

    async def label(self, prompt: str, *, schema: dict, model: str, effort: str) -> LabelResult: ...

ERROR_HINTS = {
    "authentication_failed": "The API key was rejected. Check ANTHROPIC_API_KEY on the mini PC.",
    "billing_error": "The API account has no credit left.",
    "rate_limit": "The API is rate limiting requests. Try again in a minute.",
    "invalid_request": "The API rejected the request. The page may be too long.",
    "server_error": "The API had a server error. Try again.",
}
PLAN_ERROR_HINTS = {
    "authentication_failed": (
        f"Claude Code's login was rejected. Make a new token with `claude setup-token` and "
        f"put it in {TOKEN_ENV} in .env on the mini PC."
    ),
    "billing_error": "The Claude plan has no usage available.",
    "rate_limit": "Your Claude plan's usage limit is reached for now. Try again later.",
    "invalid_request": "Claude rejected the request. The page may be too long.",
    "server_error": "Claude had a server error. Try again.",
}

NOT_WORTH_RETRYING = ("authentication_failed", "billing_error")
# A plan limit lasts hours, so waiting for the SDK's retries would only hang the panel.
PLAN_NOT_WORTH_RETRYING = ("authentication_failed", "billing_error", "rate_limit")


class SdkStudyAgent:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.plan = settings.study_backend == "subscription"
        self.hints = PLAN_ERROR_HINTS if self.plan else ERROR_HINTS
        self.give_up_on = PLAN_NOT_WORTH_RETRYING if self.plan else NOT_WORTH_RETRYING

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
            env=self.env(),
        )

    def env(self) -> dict[str, str]:
        env = {
            # Keep transcripts in our data folder so sessions survive restarts and
            # container rebuilds. Resume looks them up here.
            "CLAUDE_CONFIG_DIR": str(self.settings.claude_config_dir.resolve()),
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        }
        if self.plan:
            # On the plan, Claude Code signs in with CLAUDE_CODE_OAUTH_TOKEN. An API key in
            # its environment would win and bill the API account, so it must not see one.
            # run_turn() also checks what Claude Code reports, as the Polish job does.
            env["ANTHROPIC_API_KEY"] = ""
        return env

    def label_options(self, schema: dict, model: str, effort: str) -> Any:
        from claude_agent_sdk import ClaudeAgentOptions

        return ClaudeAgentOptions(
            system_prompt=MAP_LABEL_SYSTEM,
            model=model,
            effort=effort,
            tools=[],
            permission_mode="dontAsk",
            setting_sources=[],
            cwd=str(self.label_dir()),
            # A request of its own: it does not continue the session's conversation, and no
            # transcript is kept of it.
            resume=None,
            max_turns=3,
            output_format={"type": "json_schema", "schema": schema},
            extra_args={"no-session-persistence": None},
            env=self.env(),
        )

    def label_dir(self) -> Path:
        return self.settings.study_dir / "_labels"

    def _check_token(self) -> None:
        if self.plan and not os.environ.get(TOKEN_ENV):
            raise AgentError(
                f"The study companion is set to the Claude plan, but {TOKEN_ENV} is not set "
                "on the mini PC. Add it to .env (make it with `claude setup-token`), or set "
                "STUDY_BACKEND=api."
            )

    async def run_turn(
        self, prompt: str, *, workdir: Path, resume: str | None, model: str, effort: str
    ) -> TurnResult:
        self._check_token()
        workdir.mkdir(parents=True, exist_ok=True)
        self.settings.claude_config_dir.mkdir(parents=True, exist_ok=True)
        result, texts = await self._ask(prompt, self.options(workdir, resume, model, effort))

        text = (result.result or "\n\n".join(texts)).strip()
        if not text:
            raise AgentError("The study agent returned an empty answer.")
        return TurnResult(
            text=text,
            sdk_session_id=result.session_id,
            session_cost_usd=result.total_cost_usd,
            model=self._model_used(result, model),
            usage=result.usage or {},
            plan=self.plan,
        )

    async def label(self, prompt: str, *, schema: dict, model: str, effort: str) -> LabelResult:
        """One request with a structured answer, outside every conversation."""
        self._check_token()
        self.label_dir().mkdir(parents=True, exist_ok=True)
        self.settings.claude_config_dir.mkdir(parents=True, exist_ok=True)
        result, _ = await self._ask(prompt, self.label_options(schema, model, effort))
        if result.structured_output is None:
            raise AgentError("No usable keywords this time.")
        return LabelResult(
            data=result.structured_output,
            cost_usd=float(result.total_cost_usd or 0.0),
            model=self._model_used(result, model),
            usage=result.usage or {},
            plan=self.plan,
        )

    @staticmethod
    def _model_used(result: Any, model: str) -> str:
        # Claude Code may use a small model on the side; report the one we asked for.
        models = list((result.model_usage or {}).keys())
        return model if model in models or not models else models[0]

    async def _ask(self, prompt: str, options: Any) -> tuple[Any, list[str]]:
        """Run one request and return its successful ResultMessage and the texts on the way.
        Every failure becomes an AgentError written for the reader."""
        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeSDKError,
            CLINotFoundError,
            ResultMessage,
            SystemMessage,
            TextBlock,
            query,
        )

        texts: list[str] = []
        api_error: str | None = None
        result: Any = None
        gave_up = False
        wrong_credential: str | None = None
        # query() yields messages as the agent works: a system "init" message, the
        # assistant's messages, and last a ResultMessage with the outcome and the cost.
        stream = query(prompt=prompt, options=options)
        try:
            async for message in stream:
                if self.plan and isinstance(message, SystemMessage) and message.subtype == "init":
                    source = message.data.get("apiKeySource")
                    if source not in (None, "none"):
                        wrong_credential = str(source)
                        break  # stop before the first request is sent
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
                    if api_error in self.give_up_on:
                        gave_up = True
                        break
        except CLINotFoundError as exc:
            raise AgentError("The Agent SDK's Claude Code program is missing on the server.") from exc
        except ClaudeSDKError as exc:
            log.exception("Agent SDK failure")
            # An error result raises too; the reason seen on the way explains it best.
            hint = self.hints.get(api_error or "") or self.hints.get(
                str(getattr(exc, "terminal_reason", "") or "")
            )
            raise AgentError(hint or f"The study agent stopped unexpectedly: {exc}") from exc
        finally:
            await stream.aclose()  # also stops the subprocess when we left the loop early

        if wrong_credential:
            raise AgentError(
                f"Claude Code would use {wrong_credential} instead of your Claude plan, so the "
                "request was stopped. Remove the API key from its environment, or set "
                "STUDY_BACKEND=api."
            )
        if gave_up:
            raise AgentError(self.hints[api_error])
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
                self.hints.get(api_error or "")
                or f"The study agent could not finish ({result.terminal_reason or result.subtype})."
            )
        return result, texts
