"""The daily Polish job: a tool-use loop on the Messages API, written by hand.

How one run works:

1. We send Claude the request (how many words, which words the learner already has)
   together with one tool, `save_word_card`.
2. Claude answers with `tool_use` blocks, one per word. Nothing has been saved yet:
   a tool call is only Claude *asking* us to run the tool.
3. We run each call ourselves (validate, check for duplicates, write to SQLite) and send
   the outcomes back as `tool_result` blocks in the next user message.
4. If a word was rejected, Claude sees the error and picks another. Repeat until the
   target is reached or the turn limit is hit.

The API is stateless, so every request carries the whole conversation so far.

That is the POLISH_BACKEND=api path. With POLISH_BACKEND=subscription (the default) the
same cards are asked for through Claude Code on the Claude plan instead: see
`generate_cards_on_plan` and subscription.py.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import ValidationError

from .. import costs, db
from ..config import Settings
from . import content, subscription
from .cards import CARDS_SCHEMA, SAVE_WORD_CARD_TOOL, WordCard

log = logging.getLogger(__name__)

JOB_NAME = "polish-daily"
MAX_TURNS = 8
MAX_PLAN_ROUNDS = 4
MAX_TOKENS = 16000
FALLBACK_BETA = "server-side-fallback-2026-07-01"

BASE_PROMPT = """\
You choose daily Polish vocabulary for one learner and write a memorable card for each word.

The learner studies a few new words every day and remembers them with the keyword
method, extended to the whole word: a chain of sound-alikes. You split the Polish word
into its spoken chunks and find, for each chunk, a keyword in a language the learner
already speaks that sounds like it. Then you write a little story that meets the keywords
in the same order and ends with the word's meaning. Later, telling the story in order
gives back every sound of the Polish word, and its ending gives back the meaning; hearing
the word brings back the story.

The keyword chain (sound_parts):
- Split the word as it is pronounced, in order, into its spoken chunks, usually its
  syllables: łapówka -> ła + pów + ka; przekonać -> prze + ko + nać; kot -> kot. Every
  letter belongs to a chunk and nothing is left out: the server checks that the parts
  spell the whole word. Use one to four chunks; join short syllables when one keyword
  fits both.
- For each chunk choose a keyword that sounds like it read the Polish way: ł sounds like
  English w, w like v, ó like u, sz like sh, cz like ch, rz and ż like the s in
  "measure", ś and si like a soft sh, ć and ci like a soft ch, c like ts, ch like h, ę
  and ą are nasal (em, en, om, on). A keyword may be longer than its chunk when it begins
  with the chunk's sound or carries it in its stressed syllable (ka -> CAne). Say chunk
  and keyword in your head: if a listener would not hear the likeness, choose another.
- Each keyword is an everyday word the learner knows instantly, the kind a child uses
  (cane, letto, pizza, treno), and concrete enough to draw. Never a rare, literary,
  technical, regional or foreign word (not CELLO, DARDO, GIUTA), and never a translation
  or near-synonym of the meaning, which would only confuse.
- Polish stresses the last-but-one syllable; give that chunk's keyword the biggest role.
- Every keyword is heard in the cartoon: it is spoken aloud when it appears.
- When the request lists keywords other cards already use, give the same chunk a
  different keyword in a new word, or the cards blur together (u- as UVA in three unrelated
  words). Keep a listed keyword only when the chunk is the same prefix or root with the
  same meaning (prze- in two prze- verbs). Within one answer, too, no two words share a
  keyword for the same chunk.

The story is ONE absurd picture with a punchline, and the picture is the meaning:
- One scene, one moment, one central figure or machine that is absurd in itself (a
  grape the size of a car, a cow on the high diving board). Every keyword is part of
  that figure: something it is, wears, eats, rides, holds or does. A keyword is never a
  prop that walks on only to carry its sound.
- No relay. Never "A bumps into B, which falls on C, and so...". Chains of cause and
  effect are forgotten; one strong image is not.
- What the figure does IS the meaning: describing the picture must be saying the
  translation. If someone saw only the cartoon, with no words, which one word would they
  say it shows? If it is not the translation (for example "scared" instead of
  "hesitant", "poor" instead of "stingy", "sad" instead of "relieved"), change the scene.
- For an abstract word, use the most recognisable body language or everyday situation
  of that meaning and blow it up (hesitating: one hoof forward and back at the edge of
  the diving board; stingy: one crumb served to hungry guests, the money padlocked).
  Make it physical: impossible size or number, motion, a strong reaction.
- If the word has several meanings, build the scene on the first and most common one,
  and list that one first in the translation.
- End on a punchline: an exaggeration, a reversal, a bit of cheek or a ridiculous
  consequence, the kind of joke an adult grins at. Never a polite ending ("and everyone
  was happy", "so he went home"). No pun that needs explaining, nothing crude.
- Two or three short sentences, the keywords in the same order as their chunks, every
  keyword in CAPITALS inside the story.

A miniature to show the shape (an illustration only, not a card to copy):
- Good, leniwy (lazy), LE + NI + WY -> LEONE, NIDO, VINO: "Un LEONE enorme sta sdraiato
  in un NIDO e apre la bocca perché un passerotto gli versi il VINO. Quando il nido
  prende fuoco, non si alza: chiede al passerotto di soffiare più forte." One figure,
  every keyword is his, and the ending is laziness pushed to the absurd.
- Bad, same word: "Un LEONE inciampa in un NIDO, che cade in una botte di VINO, e tutti
  diventano pigri." A relay, and the meaning is only said, never shown.

The art direction (image_prompt) draws that same scene: the central figure appears, each
keyword shows up on it in order, and the punchline acts out the meaning. An animator
turns it into a cartoon of six to ten seconds with sound, so it has to be something that
can be seen and acted out without words.

Choosing words:
- The request gives the learner's level (CEFR, A1 to C1). Choose words that belong to that
  level: words a learner at that level does not know yet but will meet often in real
  life, at work, in the news or in books. Above A2, assume every basic word (house,
  water, bread, cat, day, numbers, colours, family) is already known even if it is not
  in their list, and never give those.
- Prefer words that open up conversations: useful verbs and adjectives as much as nouns.
- Skip words they already have (the request lists them).
- Give each word in its dictionary form.
- Write the example sentence at the learner's level.
"""

# The Messages API path saves cards through a tool, one call per word.
SYSTEM_PROMPT = BASE_PROMPT + """
Save every card with the save_word_card tool. If a save is rejected, read the error and
choose a different word. When the requested number of cards is saved, stop; no summary
is needed.
"""

# The plan path asks for all the cards at once as structured output.
PLAN_SYSTEM_PROMPT = BASE_PROMPT + """
Answer with the cards in the requested JSON format, exactly as many as the request asks
for.
"""


class PipelineError(RuntimeError):
    """The run could not finish (refusal, truncated response, turn limit)."""


@dataclass
class RunResult:
    day: date
    target: int
    saved: list[str] = field(default_factory=list)
    skipped: bool = False
    api_calls: int = 0
    cost_usd: float = 0.0


def pick_from_pool(
    conn: sqlite3.Connection, count: int, skip: frozenset[str] | set[str] = frozenset()
) -> list[dict[str, str]]:
    """The next `count` words of the pool, at the learner's level, that they do not have yet.

    The pool (data/pool/*.json) is a list of words chosen in advance. While it has words at
    the learner's level the daily job teaches those, in order; after that Claude chooses.
    """
    level = db.get_level(conn)
    known = set(db.known_words(conn))
    failures = pool_failures(conn)
    waiting = [
        w
        for w in content.load_pool()
        if w["level"] == level
        and w["polish"] not in known
        and w["polish"] not in skip
        and failures.get(w["polish"], 0) < POOL_MAX_FAILURES
    ]
    return waiting[:count]


# A pool word whose card keeps being rejected (Claude cannot split it, or changes its form)
# must not block the daily job: after this many failed runs it is passed over for good.
POOL_FAILURES_KEY = "polish.pool_failures"
POOL_MAX_FAILURES = 2
POOL_TRIES_PER_RUN = 2


def pool_failures(conn: sqlite3.Connection) -> dict[str, int]:
    try:
        data = json.loads(db.get_setting(conn, POOL_FAILURES_KEY, "{}") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def note_pool_failures(conn: sqlite3.Connection, words: list[str]) -> None:
    if not words:
        return
    failures = pool_failures(conn)
    for word in words:
        failures[word] = int(failures.get(word, 0)) + 1
        log.warning("Pool word %r could not be saved (%d of %d)", word, failures[word], POOL_MAX_FAILURES)
    db.set_setting(conn, POOL_FAILURES_KEY, json.dumps(failures, ensure_ascii=False))


# At most this many keywords already in use are listed in a request (the newest cards'
# first): enough to steer away from reuse, small enough to keep the request short.
MAX_USED_KEYWORDS = 60


def used_keywords(conn: sqlite3.Connection, exclude: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """The keywords the learner's cards already use, as "chunk = KEYWORD (word, word)".

    `exclude` are words whose cards are being written again: their old keywords are about
    to be replaced, so they are free for them. Newest cards first up to the cap, then
    sorted by chunk so the same chunk's keywords sit together.
    """
    skip = {db.normalize_word(w) for w in exclude}
    users: dict[tuple[str, str], list[str]] = {}
    for word, chain in db.keyword_chains(conn):
        if word in skip:
            continue
        for link in chain:
            part = str(link.get("part", "")).strip().lower()
            keyword = str(link.get("keyword", "")).strip().upper()
            if not part or not keyword:
                continue
            key = (part, keyword)
            if key not in users:
                if len(users) >= MAX_USED_KEYWORDS:
                    continue
                users[key] = []
            if word not in users[key]:
                users[key].append(word)
    return [f"{part} = {keyword} ({', '.join(words)})" for (part, keyword), words in sorted(users.items())]


def used_keywords_note(used: list[str]) -> str:
    return (
        "Keywords other cards already use (chunk = KEYWORD, then the words that use it). "
        "Give these chunks different keywords in these cards, unless the chunk is the same "
        "prefix or root with the same meaning:\n" + "; ".join(used)
    )


def build_request(
    count: int,
    known: list[str],
    settings: Settings,
    level: str = db.DEFAULT_LEVEL,
    assigned: list[dict[str, str]] | None = None,
    used: list[str] | None = None,
) -> str:
    """The user message: today's target, the learner's level and languages, known words.

    `assigned` are words taken from the pool: Claude writes their cards instead of choosing.
    `used` are the keywords other cards already use (see used_keywords).
    """
    parts = [
        f"Save {count} new Polish word card{'s' if count != 1 else ''} for today.",
        f"The learner's level is {level} ({db.LEVELS[level]}).",
        f"Write translations and scenes in {settings.translation_language}.",
        f"Take sound-alikes from these languages, which the learner speaks: "
        f"{settings.mnemonic_languages}.",
    ]
    if settings.learner_note:
        parts.append(f"About the learner: {settings.learner_note}")
    if known:
        parts.append(
            f"The learner already has these {len(known)} words, so do not choose them:\n"
            + ", ".join(known)
        )
    else:
        parts.append("The learner has not saved any words in this app yet.")
    if assigned:
        listed = "\n".join(
            f"- {w['polish']} ({w['part_of_speech']}): {w['translation']}" for w in assigned
        )
        parts.append(
            "Write the cards for exactly these words, which were chosen for the learner. Keep "
            "each word as given, in its dictionary form; the gloss after it only tells you "
            "which meaning is meant, so write the translation yourself:\n" + listed
        )
        if count > len(assigned):
            parts.append(f"Choose the remaining {count - len(assigned)} yourself.")
    if used:
        parts.append(used_keywords_note(used))
    return "\n\n".join(parts)


def call_claude(client: Any, settings: Settings, messages: list[dict[str, Any]]) -> Any:
    """One Messages API request."""
    request: dict[str, Any] = {
        "model": settings.polish_model,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM_PROMPT,
        "tools": [SAVE_WORD_CARD_TOOL],
        "messages": messages,
        # Claude decides how much to think; effort sets the depth and the token spend.
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": settings.polish_effort},
    }
    if settings.fallbacks:
        # If the model declines for policy reasons, the API retries the same request on
        # the fallback model Anthropic recommends, inside this one call. Beta feature,
        # so it goes through client.beta.messages.
        return client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **request)
    return client.messages.create(**request)


def handle_save_word_card(
    conn: sqlite3.Connection,
    tool_input: Any,
    today: date,
    saved: list[str],
    count: int,
    story_language: str | None = None,
    allowed: set[str] | None = None,
) -> tuple[str, bool]:
    """Run one save_word_card call. Returns (result text for Claude, is_error).

    story_language is the language the story and translations were asked for in; the page
    uses it to pick the voice that reads the story aloud.
    """
    if len(saved) >= count:
        return f"All {count} cards for today are already saved. Do not save more.", True
    try:
        card = WordCard.model_validate(tool_input)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        return f"Invalid card ({problems}). Fix it and call the tool again.", True
    if allowed is not None and db.normalize_word(card.polish) not in allowed:
        return (
            f"'{card.polish}' is not one of the words you were given. Write the cards for "
            "exactly the listed words, each kept in the form it was given.",
            True,
        )
    if not db.add_card(conn, card.model_dump() | {"story_language": story_language}, today):
        return (
            f"'{card.polish}' is already in the learner's word list. Choose a different word.",
            True,
        )
    saved.append(db.normalize_word(card.polish))
    return f"Saved '{card.polish}'. {len(saved)} of {count} cards saved.", False


def generate_cards(
    conn: sqlite3.Connection, client: Any, settings: Settings, today: date, count: int
) -> RunResult:
    """Run the tool loop until `count` new cards are saved for `today`."""
    result = RunResult(day=today, target=count)
    assigned = pick_from_pool(conn, count)
    # With enough pool words for the whole run, no other word is accepted.
    allowed = {w["polish"] for w in assigned} if len(assigned) >= count else None
    messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": build_request(
                count, db.known_words(conn), settings, db.get_level(conn), assigned,
                used_keywords(conn),
            ),
        }
    ]

    for _turn in range(MAX_TURNS):
        costs.check_budget(conn, today, settings.daily_budget_usd)
        response = call_claude(client, settings, messages)
        result.api_calls += 1
        result.cost_usd += costs.record_usage(
            conn, day=today, job=JOB_NAME, requested_model=settings.polish_model, response=response
        )

        # Check why the model stopped before trusting the content.
        if response.stop_reason == "refusal":
            raise PipelineError("Claude declined the request (stop_reason: refusal).")
        if response.stop_reason == "max_tokens":
            # The reply was cut off, so a tool call in it may be incomplete. Don't run it.
            raise PipelineError(f"Response truncated at max_tokens={MAX_TOKENS}.")

        # Keep the whole assistant turn in the history, not just its text: the tool_use
        # blocks (and thinking blocks) must be sent back unchanged on the next request.
        messages.append({"role": "assistant", "content": response.content})

        tool_uses = [block for block in response.content if block.type == "tool_use"]
        if not tool_uses:
            if response.stop_reason != "end_turn":
                raise PipelineError(f"Unexpected stop_reason: {response.stop_reason!r}.")
            if len(result.saved) >= count:
                break
            # Claude stopped early. The API can't force a tool call on this model
            # (tool_choice is "auto"), so we ask again in words.
            missing = count - len(result.saved)
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"{len(result.saved)} of {count} cards are saved. "
                        f"Save {missing} more with the save_word_card tool."
                    ),
                }
            )
            continue

        # Run every tool call from this turn and return ALL results in ONE user message,
        # each matched to its call by tool_use_id. A failed call still gets a result,
        # flagged is_error, so Claude can react to it.
        tool_results = []
        for block in tool_uses:
            if block.name == SAVE_WORD_CARD_TOOL["name"]:
                text, is_error = handle_save_word_card(
                    conn, block.input, today, result.saved, count,
                    settings.translation_language, allowed,
                )
            else:
                text, is_error = f"Unknown tool: {block.name}", True
            log.info("%s -> %s", block.name, text)
            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": text,
                    "is_error": is_error,
                }
            )

        if len(result.saved) >= count:
            # Target reached. Everything is already in SQLite, so we stop here instead of
            # paying for one more request just to hear Claude say it is done.
            break
        messages.append({"role": "user", "content": tool_results})
    else:
        note_pool_failures(conn, [w["polish"] for w in assigned if w["polish"] not in result.saved])
        raise PipelineError(
            f"Stopped after {MAX_TURNS} turns with {len(result.saved)} of {count} cards saved."
        )

    return result


def generate_cards_on_plan(
    conn: sqlite3.Connection,
    settings: Settings,
    today: date,
    count: int,
    ask: Any = None,
) -> RunResult:
    """The same job through Claude Code on the Claude plan: ask for the cards as JSON.

    There is no tool to save through, so each round asks for the missing cards at once,
    and we validate and save them here with the same checks as the tool. A rejected card
    (a word the learner already has, an empty field) is reported in the next round.
    """
    ask = ask or subscription.ask
    result = RunResult(day=today, target=count)
    rejected: list[str] = []
    tries: dict[str, int] = {}  # pool words asked for in this run and not saved
    for _round in range(MAX_PLAN_ROUNDS):
        missing = count - len(result.saved)
        if missing <= 0:
            break
        # No money cap here: the plan bills nothing per request. The worst case is reaching
        # the plan's usage limit, which stops the job with a SubscriptionError.
        # A pool word that failed twice in this run gives way to the next one.
        stuck = {w for w, n in tries.items() if n >= POOL_TRIES_PER_RUN}
        assigned = pick_from_pool(conn, missing, skip=stuck)
        allowed = {w["polish"] for w in assigned} if len(assigned) >= missing else None
        prompt = build_request(
            missing, db.known_words(conn), settings, db.get_level(conn), assigned,
            used_keywords(conn),
        )
        if rejected:
            prompt += "\n\nThese earlier cards were rejected:\n- " + "\n- ".join(rejected)
        try:
            answer = ask(
                settings,
                system_prompt=PLAN_SYSTEM_PROMPT,
                prompt=prompt,
                schema=CARDS_SCHEMA,
                model=settings.polish_model,
                effort=settings.polish_effort,
            )
        except subscription.AnswerError as exc:
            raise PipelineError(str(exc)) from exc
        result.api_calls += 1
        result.cost_usd += subscription.record(conn, day=today, job=JOB_NAME, answer=answer)

        cards = answer.data.get("cards") if isinstance(answer.data, dict) else None
        if not isinstance(cards, list):
            raise PipelineError("Claude Code's answer had no list of cards.")
        for item in cards:
            if len(result.saved) >= count:
                break
            text, is_error = handle_save_word_card(
                conn, item, today, result.saved, count, settings.translation_language, allowed
            )
            log.info("card -> %s", text)
            if is_error:
                rejected.append(text)
        for word in assigned:
            if word["polish"] in result.saved:
                tries.pop(word["polish"], None)
            else:
                tries[word["polish"]] = tries.get(word["polish"], 0) + 1
    note_pool_failures(conn, [w for w, n in tries.items() if n >= POOL_TRIES_PER_RUN])
    if len(result.saved) < count:
        raise PipelineError(
            f"Stopped after {MAX_PLAN_ROUNDS} rounds with {len(result.saved)} of {count} cards saved."
        )
    return result


def run_daily(
    conn: sqlite3.Connection,
    client: Any,
    settings: Settings,
    today: date,
    extra: int | None = None,
) -> RunResult:
    """Top today's set up to the words-per-day setting, or add `extra` more words.

    Safe to run more than once a day: cards are saved one by one, so a run that failed
    halfway is completed by the next one, and a complete day is skipped.
    """
    target = db.get_words_per_day(conn)
    have = len(db.cards_for_day(conn, today))
    count = extra if extra is not None else target - have
    if count <= 0:
        log.info("Today's %d cards already exist; nothing to do.", have)
        return RunResult(day=today, target=target, skipped=True)
    if settings.polish_backend == "subscription":
        return generate_cards_on_plan(conn, settings, today, count)
    return generate_cards(conn, client, settings, today, count)


# ---------- remaking cards the learner already has ----------

REMAKE_JOB = "polish-remake"
REMAKE_ROUNDS = 2


@dataclass
class RemakeResult:
    remade: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    cost_usd: float = 0.0


def _cards_on_api(
    conn: sqlite3.Connection, client: Any, settings: Settings, prompt: str, today: date
) -> tuple[Any, float]:
    """One Messages API request that answers with cards as structured output."""
    costs.check_budget(conn, today, settings.daily_budget_usd)
    request: dict[str, Any] = {
        "model": settings.polish_model,
        "max_tokens": MAX_TOKENS,
        "system": PLAN_SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": prompt}],
        "thinking": {"type": "adaptive"},
        "output_config": {
            "effort": settings.polish_effort,
            "format": {"type": "json_schema", "schema": CARDS_SCHEMA},
        },
    }
    if settings.fallbacks:
        response = client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **request)
    else:
        response = client.messages.create(**request)
    cost = costs.record_usage(
        conn, day=today, job=REMAKE_JOB, requested_model=settings.polish_model, response=response
    )
    if response.stop_reason in ("refusal", "max_tokens"):
        raise PipelineError(f"Claude did not finish the cards (stop_reason: {response.stop_reason}).")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        return json.loads(text), cost
    except ValueError as exc:
        raise PipelineError(f"Unusable answer: {exc}") from exc


def remake_cards(
    conn: sqlite3.Connection,
    client: Any,
    settings: Settings,
    words: list[str],
    today: date,
    ask: Any = None,
) -> RemakeResult:
    """Write these cards again under the current rules (keyword chain, story, language).

    The word itself, the day it was added and its review progress stay; the text of the
    card is replaced and its picture is dropped, to be drawn again from the new story.
    """
    ask = ask or subscription.ask
    result = RemakeResult()
    rows = {}
    for word in words:
        row = db.get_word(conn, word)
        if row is None or row["source"] != "daily":
            result.failed[word] = "not a daily card in the word list"
        else:
            rows[row["polish"]] = row
    todo = dict(rows)
    rejected: list[str] = []
    for _round in range(REMAKE_ROUNDS):
        if not todo:
            break
        listed = "\n".join(
            f"- {r['polish']} ({r['part_of_speech']}): {r['translation']}" for r in todo.values()
        )
        # The words being remade may keep their own old keywords; every other card's apply.
        used = used_keywords(conn, exclude=set(todo))
        prompt = "\n\n".join(
            [
                f"Write new cards for these {len(todo)} Polish words, which the learner is "
                "already studying. Keep each word exactly as given; the gloss after it only "
                "tells you which meaning is meant:\n" + listed,
                f"The learner's level is {db.get_level(conn)}.",
                f"Write translations and stories in {settings.translation_language}.",
                f"Take keywords from these languages, which the learner speaks: "
                f"{settings.mnemonic_languages}.",
            ]
            + (["These earlier cards were rejected:\n- " + "\n- ".join(rejected)] if rejected else [])
            + ([used_keywords_note(used)] if used else [])
        )
        if settings.polish_backend == "subscription":
            try:
                answer = ask(
                    settings,
                    system_prompt=PLAN_SYSTEM_PROMPT,
                    prompt=prompt,
                    schema=CARDS_SCHEMA,
                    model=settings.polish_model,
                    effort=settings.polish_effort,
                )
            except subscription.AnswerError as exc:
                raise PipelineError(str(exc)) from exc
            data = answer.data
            result.cost_usd += subscription.record(conn, day=today, job=REMAKE_JOB, answer=answer)
        else:
            data, cost = _cards_on_api(conn, client, settings, prompt, today)
            result.cost_usd += cost
        cards = data.get("cards") if isinstance(data, dict) else None
        if not isinstance(cards, list):
            raise PipelineError("The answer had no list of cards.")
        for item in cards:
            try:
                card = WordCard.model_validate(item)
            except ValidationError as exc:
                problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
                name = item.get("polish") if isinstance(item, dict) else "?"
                rejected.append(f"'{name}': invalid card ({problems})")
                continue
            row = todo.pop(db.normalize_word(card.polish), None)
            if row is None:
                if db.normalize_word(card.polish) not in rows:  # (a word sent twice is just skipped)
                    rejected.append(
                        f"'{card.polish}' is not one of the words asked for: keep each word "
                        "exactly as given, in the same form"
                    )
                continue
            db.update_card(
                conn, row["id"], card.model_dump() | {"story_language": settings.translation_language}
            )
            result.remade.append(row["polish"])
    for word in todo:
        result.failed[word] = "no valid card after two tries"
    return result
