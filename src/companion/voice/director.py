"""Claude writes the hidden voice script of a story: where the mood changes, how each part
is delivered, and a few vocal tags. Same backend as the Polish job (the Claude plan through
Claude Code, or the Messages API with POLISH_BACKEND=api), logged as job `voice-script`.

Only the story, its language and its keywords are sent: never the learner's note or any
setting. Whatever comes back is checked by script.validate(); anything wrong, and the
story is read as it is (script.plain), so a recording never waits on Claude.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date
from typing import Any

from .. import costs
from ..config import Settings
from ..polish import subscription
from ..polish.pipeline import FALLBACK_BETA
from . import script

log = logging.getLogger(__name__)

JOB_NAME = "voice-script"
MAX_TOKENS = 8000

SYSTEM_PROMPT = f"""\
You direct a voice actor who reads a short absurd mnemonic story to a language learner.
The story must be heard exactly as written: do not add, remove, reorder or change a single
word, letter, capital or punctuation mark. You only (1) cut it into 1 to 4 consecutive
segments where the mood changes, (2) give each segment a delivery style in at most 8
English words, and (3) insert a few vocal tags.

Make it a comic performance, bigger than life: contrast is what makes it funny and
memorable (a solemn documentary voice, then breathless panic; a conspiratorial hush, then
a triumphant shout). The words in CAPITALS are the keywords the learner must remember: put
a <short pause> just before the most important one or two so they land, and let the
reaction (<gasp>, <shriek>, <groan>) come right BEFORE the absurd thing is revealed and
the laugh (<laugh>, <giggle>, <snicker>, <cackle>) right AFTER the punchline. 3 to 7 tags
in all; a tag on every sentence kills the joke.

Tags are always in English, in angle brackets, between words (never inside one), and only
from this list: {", ".join(f"<{t}>" for t in sorted(script.TAGS))}.
Whispering, speed, volume and mood go in the style, never in the text. No names, ages,
genders or accents in a style. Never write stage directions in the text: every word in it
is spoken aloud.

The segments, read one after the other with the tags taken out, must give back the story
exactly. Answer in the requested JSON format."""

SCHEMA = {
    "type": "object",
    "properties": {
        "segments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "style": {"type": "string"}},
                "required": ["text", "style"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["segments"],
    "additionalProperties": False,
}


def build_request(story: str, language: str, keywords: list[str]) -> str:
    lines = [f"Story ({language or 'its own language'}):", story]
    if keywords:
        lines += ["", "Keywords to make land, in order: " + ", ".join(keywords)]
    return "\n".join(lines)


def _ask_on_plan(settings: Settings, conn: sqlite3.Connection, prompt: str, today: date) -> Any:
    answer = subscription.ask(
        settings,
        system_prompt=SYSTEM_PROMPT,
        prompt=prompt,
        schema=SCHEMA,
        model=settings.voice_script_model or settings.polish_model,
        effort=settings.voice_script_effort,
    )
    subscription.record(conn, day=today, job=JOB_NAME, answer=answer)
    return answer.data


def _ask_on_api(settings: Settings, conn: sqlite3.Connection, client: Any, prompt: str, today: date) -> Any:
    model = settings.voice_script_model or settings.polish_model
    costs.check_budget(conn, today, settings.daily_budget_usd)
    request: dict[str, Any] = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": prompt}],
        "thinking": {"type": "adaptive"},
        "output_config": {
            "effort": settings.voice_script_effort,
            "format": {"type": "json_schema", "schema": SCHEMA},
        },
    }
    if settings.fallbacks:
        response = client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **request)
    else:
        response = client.messages.create(**request)
    costs.record_usage(conn, day=today, job=JOB_NAME, requested_model=model, response=response)
    if response.stop_reason in ("refusal", "max_tokens"):
        raise ValueError(f"no finished script (stop_reason: {response.stop_reason})")
    text = next((b.text for b in response.content if b.type == "text"), "")
    return json.loads(text)


def write_script(
    conn: sqlite3.Connection,
    settings: Settings,
    today: date,
    story: str,
    language: str,
    keywords: list[str],
    client: Any = None,
) -> tuple[list[dict[str, str]], str]:
    """(segments, who wrote them: "ai" or "plain"). Never raises: the plain script is the
    answer to every failure."""
    if settings.voice_script != "ai":
        return script.plain(story), "plain"
    prompt = build_request(story, language, keywords)
    try:
        if settings.polish_backend == "api":
            if client is None:
                raise ValueError("no Messages API client")
            data = _ask_on_api(settings, conn, client, prompt, today)
        else:
            data = _ask_on_plan(settings, conn, prompt, today)
    except Exception as exc:  # noqa: BLE001 - the story is read as it is instead
        log.warning("Voice script not written (%s: %s); reading the story as it is", type(exc).__name__, exc)
        return script.plain(story), "plain"
    segments = data.get("segments") if isinstance(data, dict) else None
    checked, refused = script.script_or_plain(story, segments)
    if refused:
        log.warning("Voice script refused (%s); reading the story as it is", refused)
        return checked, "plain"
    return checked, "ai"
