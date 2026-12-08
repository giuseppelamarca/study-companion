"""Draw each word's mnemonic scene as a tiny animated cartoon (an SVG of about six seconds).

Claude writes text, and SVG is text, so Claude can animate the scene itself: no video
model and no second account. One request per word. The answer comes back as structured
output (JSON with the SVG inside), is cleaned by svgsafe, and is saved as a file next to
the database.

Two ways to send the request, chosen by POLISH_BACKEND: "subscription" (the default) goes
through Claude Code on the Claude plan (subscription.py); "api" uses the Messages API with
the drawing rules in a cached system prompt, so the second and later words of a run reuse
them at a tenth of the price.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from .. import costs, db
from ..config import Settings
from . import subscription
from .pipeline import FALLBACK_BETA
from .svgsafe import UnsafeSvg, sanitize

log = logging.getLogger(__name__)

JOB_NAME = "polish-art"
# Non-streamed requests must stay under the SDK's 10-minute limit; 16k fits a 20 KB
# cartoon (about 7k tokens) plus thinking.
MAX_TOKENS = 16000

ART_SYSTEM_PROMPT = """\
You are the animator of a vocabulary app. For each Polish word you make one tiny cartoon,
six to ten seconds long, as a single self-contained animated SVG. It should make the
learner laugh out loud or gasp, because that is what makes the word stick.

The learner remembers the word through a chain of keywords: the Polish word is split into
its spoken chunks, and each chunk has a keyword they already know that sounds like it.
The request lists the chain in order. The cartoon acts out the story in beats:
1. Setup (about 1 s): the place and the main character pop in.
2. One beat per keyword, in the order given (about 1.5 s each): the thing named by the
   keyword joins that one scene as part of the main character (something it is,
   wears, eats, rides, holds or does), popping on in the most exaggerated way you can
   think of (zooming in, growing huge, landing with a bounce), with a big comic burst or
   speech bubble showing the keyword in capitals and, small underneath, the Polish
   chunk it stands for. The beats build up one picture; they are not a relay where each
   keyword knocks into the next. Give each keyword's bubble its own bright colour.
3. Punchline (about 2 s): the main character acts out the meaning of the Polish word,
   pushed to a joke (an exaggeration, a reversal, a ridiculous consequence), with a
   strong reaction (jaw drop, tears flying, hearts, stars, shaking).
4. Banner: the whole Polish word drops into a banner along the bottom with a bounce,
   each chunk coloured like its keyword's bubble, so the eye links every sound to its
   keyword.
With one keyword the cartoon lasts about 6 s; with four, about 10 s. After that the final
frame stays, with at most one small idle movement (a blink, steam, a wobble) looping
gently.

The punchline must show the meaning so clearly that someone who does not know the word
would name it from the picture alone. Use the classic visual signs of exactly that
meaning, exaggerated (stingy: clutching coins, a padlocked purse, a tiny portion served
to hungry guests; relief: a huge sigh, sweat flying off, shoulders dropping; to
hesitate: one foot forward, then back, at the edge). Do not show a neighbouring meaning
instead (scared for hesitant, poor for stingy, sad for tired).

Sound: the cartoon plays with a soundtrack that you write as well. Choose one ambience
for the place, and 3 to 8 sound effects, each at the second where it happens on screen
(a whoosh as something flies in, a crash on impact, a boing on a bounce, a tada or a
sad trombone on the punchline). Match the times to your animation delays. Each keyword is
spoken aloud at its time in keywords_at (when its bubble appears; one time per keyword,
in order) and the Polish word at word_at (when it lands in the banner); keep loud
effects at least 0.8 s away from those moments so the spoken words can be heard.

Style:
- Bright, saturated, joyful colours and a colourful background that fills the whole
  400 x 300 frame. Thick dark outlines (3 to 5 px). Big expressive eyes and faces.
- Exaggerate everything: squash and stretch, speed lines, motion trails, impact stars,
  sweat drops, pop-in with overshoot.
- Two or three large figures, centred. Nothing tiny: it must read on a phone at a glance.

Text: only what the request gives, exactly as given: each keyword in capitals inside its
burst or bubble, its Polish chunk small underneath, and the whole Polish word in the
final banner. Use a bold sans-serif font (font-family: Arial, Helvetica, sans-serif;
font-weight: 900) and make the keywords and the banner large and easy to read. No other
letters or numbers.

Technical rules:
- Root element: <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300">, with no
  width or height attributes.
- Animate with CSS only: @keyframes in one <style> element, with animation-delay to put
  each element on the timeline and animation-fill-mode: both. The beats play once; only
  the final idle movement repeats. No <animate>, <animateTransform> or <set>.
- A CSS transform replaces an element's transform attribute, so animate a wrapping <g>
  rather than an element positioned with transform="...". For anything you scale or
  rotate, set transform-box: fill-box and a transform-origin, so it turns around itself.
- Give every element, in its normal (not animated) style, its look in the final frame,
  and put all the animation rules inside @media (prefers-reduced-motion: no-preference)
  { ... }. Then someone who turned animations off still sees the finished last frame. An
  element that is gone by the end gets opacity: 0 in its normal style and appears only
  through its animation.
- Only SVG drawing elements. No <script>, no <foreignObject>, no <image>, no links, no
  external fonts, files or URLs; url() only for references inside the SVG, like
  url(#glow).
- Keep it under about 20 KB: reuse shapes with <defs> and <use>, keep paths simple.

Answer with the JSON object only.
"""

# The sounds the words page can make (static/sound.js synthesises each one in the
# browser, so there are no audio files). The model picks from these lists only.
AMBIENCES = [
    "none", "sea", "rain", "wind", "city", "crowd", "kitchen", "night", "birds", "party",
    "office", "circus",
]
EFFECTS = [
    "pop", "boing", "whoosh", "crash", "splash", "thud", "zap", "ding", "drumroll", "tada",
    "sad_trombone", "slide_up", "slide_down", "honk", "bubbles", "sizzle", "heartbeat",
    "tick_tock", "snore", "applause", "squeak", "rumble", "gulp", "sparkle", "footsteps",
    "knock", "cash", "alarm",
]
MAX_EFFECTS = 12
MAX_KEYWORDS = 4
CARTOON_SECONDS = 12.0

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
            "soundtrack": {
                "type": "object",
                "properties": {
                    "ambience": {
                        "type": "string",
                        "enum": AMBIENCES,
                        "description": "Background sound for the place, for the whole cartoon.",
                    },
                    "effects": {
                        "type": "array",
                        "description": "3 to 10 sound effects, in time order.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "at": {
                                    "type": "number",
                                    "description": "Seconds from the start (0 to 11).",
                                },
                                "sound": {"type": "string", "enum": EFFECTS},
                            },
                            "required": ["at", "sound"],
                            "additionalProperties": False,
                        },
                    },
                    "keywords_at": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": (
                            "Second at which each keyword is spoken (its bubble appears), "
                            "one per keyword, in the order of the chain."
                        ),
                    },
                    "word_at": {
                        "type": "number",
                        "description": "Second at which the Polish word is spoken (it lands in the banner).",
                    },
                },
                "required": ["ambience", "effects", "keywords_at", "word_at"],
                "additionalProperties": False,
            },
        },
        "required": ["svg", "alt", "soundtrack"],
        "additionalProperties": False,
    },
}


def _second(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(min(max(float(value), 0.0), CARTOON_SECONDS), 2)


def clean_soundtrack(raw: Any) -> dict[str, Any] | None:
    """Keep only known sounds and sensible times. None if there is nothing usable.

    The page plays this, so it is treated like the SVG: untrusted until checked. A bad
    soundtrack never costs the picture; the cartoon is then simply silent.
    """
    if not isinstance(raw, dict):
        return None
    effects = []
    for item in raw.get("effects") or []:
        if not isinstance(item, dict) or item.get("sound") not in EFFECTS:
            continue
        at = _second(item.get("at"))
        if at is not None:
            effects.append({"at": at, "sound": item["sound"]})
    effects = sorted(effects, key=lambda e: e["at"])[:MAX_EFFECTS]
    ambience = raw.get("ambience") if raw.get("ambience") in AMBIENCES else "none"
    times = raw.get("keywords_at")
    if not isinstance(times, list):
        times = [raw.get("keyword_at")]  # an older single-keyword soundtrack
    keywords_at = [t for t in (_second(t) for t in times[:MAX_KEYWORDS]) if t is not None]
    track = {
        "ambience": ambience,
        "effects": effects,
        "keywords_at": keywords_at,
        "word_at": _second(raw.get("word_at")),
    }
    if ambience == "none" and not effects and not keywords_at and track["word_at"] is None:
        return None
    return track


class ArtError(RuntimeError):
    pass


@dataclass
class ArtResult:
    drawn: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    cost_usd: float = 0.0


def images_dir(settings: Settings) -> Path:
    return settings.data_dir / "images"


def keyword_chain(card: sqlite3.Row) -> list[dict[str, str]]:
    """The card's keyword chain; an older card has a single keyword for the whole word."""
    if card["sound_parts"]:
        return json.loads(card["sound_parts"])
    return [{"part": card["polish"], "keyword": card["sound_alike"]}]


def scene_request(card: sqlite3.Row) -> str:
    chain = keyword_chain(card)
    beats = "\n".join(
        f"  {i}. {p['keyword'].upper()}  (for the Polish chunk \"{p['part']}\")"
        for i, p in enumerate(chain, 1)
    )
    return (
        f"Polish word: {card['polish']} ({card['part_of_speech']}), meaning "
        f"\"{card['translation']}\".\n"
        f"Keyword chain ({card['sound_alike_language']}), one beat per keyword, in this order:\n"
        f"{beats}\n"
        f"Story to animate: {card['scene']}\n"
        f"Art direction: {card['image_prompt']}\n"
        f"Polish word for the final banner: {card['polish']}"
    )


def call_claude(client: Any, settings: Settings, prompt: str) -> Any:
    request: dict[str, Any] = {
        "model": settings.art_model,
        "max_tokens": MAX_TOKENS,
        # The drawing rules are the same for every word, so cache them: the first call
        # of a run writes the cache, the next ones in the following minutes read it.
        "system": [
            {"type": "text", "text": ART_SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}
        ],
        "messages": [{"role": "user", "content": prompt}],
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": settings.art_effort, "format": OUTPUT_FORMAT},
    }
    if settings.fallbacks:
        return client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **request)
    return client.messages.create(**request)


def ask_on_api(
    conn: sqlite3.Connection,
    client: Any,
    settings: Settings,
    prompt: str,
    today: date,
    job: str = JOB_NAME,
) -> tuple[Any, float]:
    """The drawing request on the Messages API. Returns (parsed answer, cost)."""
    response = call_claude(client, settings, prompt)
    cost = costs.record_usage(
        conn, day=today, job=job, requested_model=settings.art_model, response=response
    )
    if response.stop_reason == "refusal":
        raise ArtError("Claude declined to draw this scene.")
    if response.stop_reason == "max_tokens":
        raise ArtError("The drawing was cut off before it was finished.")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        return json.loads(text), cost
    except ValueError as exc:
        raise ArtError(f"Unusable drawing: {exc}") from exc


def ask_on_plan(
    conn: sqlite3.Connection, settings: Settings, prompt: str, today: date, job: str = JOB_NAME
) -> tuple[Any, float]:
    """The drawing request through Claude Code on the Claude plan. Returns (answer, cost)."""
    try:
        answer = subscription.ask(
            settings,
            system_prompt=ART_SYSTEM_PROMPT,
            prompt=prompt,
            schema=OUTPUT_FORMAT["schema"],
            model=settings.art_model,
            effort=settings.art_effort,
        )
    except subscription.AnswerError as exc:
        raise ArtError(str(exc)) from exc
    return answer.data, subscription.record(conn, day=today, job=job, answer=answer)


def draw_cartoon(
    conn: sqlite3.Connection,
    client: Any,
    settings: Settings,
    prompt: str,
    relative: str,
    today: date,
    job: str = JOB_NAME,
) -> tuple[str, str | None, float]:
    """Ask for one cartoon and save it under images/<relative>.

    Returns (alt text, soundtrack as JSON or None, cost). Raises ArtError for a failed
    drawing; subscription.SubscriptionError when Claude Code cannot work at all.
    """
    if settings.polish_backend == "subscription":
        # No money cap on the plan: it bills nothing per request.
        answer, cost = ask_on_plan(conn, settings, prompt, today, job)
    else:
        costs.check_budget(conn, today, settings.daily_budget_usd)
        answer, cost = ask_on_api(conn, client, settings, prompt, today, job)
    try:
        svg = sanitize(answer["svg"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ArtError(f"Unusable drawing: {exc}") from exc
    soundtrack = clean_soundtrack(answer.get("soundtrack"))
    path = images_dir(settings) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(svg, encoding="utf-8")
    tmp.replace(path)  # never leave a half-written picture behind
    return str(answer.get("alt", ""))[:300], json.dumps(soundtrack) if soundtrack else None, cost


def draw_card(
    conn: sqlite3.Connection, client: Any, settings: Settings, card: sqlite3.Row, today: date
) -> float:
    """Draw one card's picture and store it. Returns the cost.

    Raises ArtError for a failed drawing; subscription.SubscriptionError when Claude Code
    cannot work at all, which stops the run.
    """
    relative = f"polish/{card['id']}.svg"
    alt, soundtrack, cost = draw_cartoon(
        conn, client, settings, scene_request(card), relative, today
    )
    conn.execute(
        "UPDATE words SET image_path = ?, image_alt = ?, image_sound = ? WHERE id = ?",
        (relative, alt, soundtrack, card["id"]),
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

    One failed drawing does not stop the others; it is retried on the next run. On the API,
    reaching the daily budget stops the run (costs.BudgetExceeded propagates).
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


def redraw(
    conn: sqlite3.Connection, client: Any, settings: Settings, words: list[str], today: date
) -> ArtResult:
    """Draw these words again, even if they already have a picture (to try a new style).

    The old picture stays until the new one is saved, so a failure loses nothing.
    """
    result = ArtResult()
    for word in words:
        card = db.get_word(conn, word)
        if card is None or card["scene"] is None:
            result.failed[word] = "not a daily card in the word list"
            continue
        try:
            result.cost_usd += draw_card(conn, client, settings, card, today)
        except ArtError as exc:
            log.warning("No new picture for %s: %s", word, exc)
            result.failed[word] = str(exc)
            continue
        result.drawn.append(card["polish"])
    return result
