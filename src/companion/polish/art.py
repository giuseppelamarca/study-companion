"""Draw each word's mnemonic scene as a small animated SVG picture.

Claude writes text, and SVG is text, so Claude can draw the picture itself: no second
model and no second account. One request per word, with the drawing rules in a cached
system prompt, so the second and later words of a run reuse them at a tenth of the price.
The answer comes back as structured output (JSON with the SVG inside), is cleaned by
svgsafe, and is saved as a file next to the database.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from .. import costs
from ..config import Settings
from .pipeline import FALLBACK_BETA
from .svgsafe import UnsafeSvg, sanitize

log = logging.getLogger(__name__)

JOB_NAME = "polish-art"
# Non-streamed requests must stay under the SDK's 10-minute limit; 16k is plenty for a
# 12 KB picture plus thinking.
MAX_TOKENS = 16000

ART_SYSTEM_PROMPT = """\
You are the illustrator of a vocabulary app. For each Polish word you draw one small
comic panel that shows its mnemonic scene, as a single self-contained, animated SVG.

The learner remembers the word through a sound-alike keyword from a language they know.
The panel must make the link visible at a glance: the thing named by the sound-alike and
the meaning of the Polish word, together in one funny or emotional moment. Someone who
looks at the picture for two seconds should be able to say what is happening.

Drawing rules:
- Root element: <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300">. No width
  or height attributes. Fill the whole 400 x 300 frame with a background.
- Flat comic style: bold shapes, dark outlines of 3 to 4 px, a limited palette of four to
  six warm, saturated colours, simple faces with big expressive eyes.
- Two or three main figures at most, large and centred, with a hint of setting behind
  them. No tiny details that vanish on a phone screen.
- Animation: one or two gentle looping movements that tell the story (a bounce, a wobble,
  rising steam, blinking, a sweat drop), made with CSS @keyframes in a <style> element or
  with <animate>/<animateTransform>, each loop 1.5 to 4 seconds. Wrap the CSS animations
  in @media (prefers-reduced-motion: no-preference) { ... }.
- No text, letters or numbers anywhere in the picture: the app shows the words itself.
- Only SVG drawing elements. No <script>, no <foreignObject>, no <image>, no links, no
  external fonts, files or URLs; url() only for references inside the SVG, like
  url(#shadow).
- Keep it compact: under about 12 KB of SVG. Reuse shapes with <defs>/<use>.

Answer with the JSON object only.
"""

OUTPUT_FORMAT = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "svg": {"type": "string", "description": "The complete SVG document."},
            "alt": {
                "type": "string",
                "description": "One sentence describing the picture, for screen readers.",
            },
        },
        "required": ["svg", "alt"],
        "additionalProperties": False,
    },
}


class ArtError(RuntimeError):
    pass


@dataclass
class ArtResult:
    drawn: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    cost_usd: float = 0.0


def images_dir(settings: Settings) -> Path:
    return settings.data_dir / "images"


def scene_request(card: sqlite3.Row) -> str:
    return (
        f"Polish word: {card['polish']} ({card['part_of_speech']}), meaning "
        f"\"{card['translation']}\".\n"
        f"Sound-alike keyword: \"{card['sound_alike']}\" ({card['sound_alike_language']}).\n"
        f"Scene to draw: {card['scene']}\n"
        f"Art direction: {card['image_prompt']}"
    )


def call_claude(client: Any, settings: Settings, card: sqlite3.Row) -> Any:
    request: dict[str, Any] = {
        "model": settings.art_model,
        "max_tokens": MAX_TOKENS,
        # The drawing rules are the same for every word, so cache them: the first call
        # of a run writes the cache, the next ones in the following minutes read it.
        "system": [
            {"type": "text", "text": ART_SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}
        ],
        "messages": [{"role": "user", "content": scene_request(card)}],
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": settings.art_effort, "format": OUTPUT_FORMAT},
    }
    if settings.fallbacks:
        return client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **request)
    return client.messages.create(**request)


def draw_card(
    conn: sqlite3.Connection, client: Any, settings: Settings, card: sqlite3.Row, today: date
) -> float:
    """Draw one card's picture and store it. Returns the cost. Raises ArtError."""
    costs.check_budget(conn, today, settings.daily_budget_usd)
    response = call_claude(client, settings, card)
    cost = costs.record_usage(
        conn, day=today, job=JOB_NAME, requested_model=settings.art_model, response=response
    )
    if response.stop_reason == "refusal":
        raise ArtError("Claude declined to draw this scene.")
    if response.stop_reason == "max_tokens":
        raise ArtError("The drawing was cut off before it was finished.")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        answer = json.loads(text)
        svg = sanitize(answer["svg"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ArtError(f"Unusable drawing: {exc}") from exc

    relative = f"polish/{card['id']}.svg"
    path = images_dir(settings) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(svg, encoding="utf-8")
    tmp.replace(path)  # never leave a half-written picture behind
    conn.execute(
        "UPDATE words SET image_path = ?, image_alt = ? WHERE id = ?",
        (relative, str(answer.get("alt", ""))[:300], card["id"]),
    )
    conn.commit()
    return cost


def cards_without_picture(conn: sqlite3.Connection, day: date | None = None) -> list[sqlite3.Row]:
    query = "SELECT * FROM words WHERE source = 'daily' AND image_path IS NULL AND scene IS NOT NULL"
    params: tuple[Any, ...] = ()
    if day is not None:
        query += " AND added_on = ?"
        params = (day.isoformat(),)
    return conn.execute(query + " ORDER BY added_on DESC, id", params).fetchall()


def draw_missing(
    conn: sqlite3.Connection,
    client: Any,
    settings: Settings,
    today: date,
    day: date | None = None,
) -> ArtResult:
    """Draw every card of `day` (or of any day) that has no picture yet.

    One failed drawing does not stop the others; it is retried on the next run. Reaching
    the daily budget stops the run (costs.BudgetExceeded propagates).
    """
    result = ArtResult()
    for card in cards_without_picture(conn, day):
        try:
            result.cost_usd += draw_card(conn, client, settings, card, today)
        except ArtError as exc:
            log.warning("No picture for %s: %s", card["polish"], exc)
            result.failed[card["polish"]] = str(exc)
            continue
        result.drawn.append(card["polish"])
    return result
