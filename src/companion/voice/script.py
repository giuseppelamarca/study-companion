"""The hidden voice script of a story: the same words, cut into a few segments with a
delivery style each and a few vocal tags (<gasp>, <laugh>) that only the voice hears.

Gemini reads its text strictly word for word, so the script is checked here before it is
sent: once the tags are taken out, it must be the story exactly, capitals and punctuation
included. A script that is not is refused, and the story is read as it is in one lively
voice (`plain`). Nothing in this module calls anything: it is pure and fully tested.
"""

from __future__ import annotations

import re
from typing import Any

# Bump when the way scripts are written changes, so every story is recorded again.
# "2": each recording now begins with the cartoon's keywords and the Polish word.
SCRIPT_VERSION = "2"

# The vocal tags Google documents for Gemini TTS. What another tag does is not documented
# (it may be read aloud), so any other is removed before sending.
TAGS = frozenset({
    "argh", "breath", "heavy breath", "exhales", "cackle", "cheer", "chuckle", "chuckles",
    "cough", "cry", "gasp", "giggle", "groan", "growl", "grunt", "grr", "hiss", "laugh",
    "laughter", "moan", "pant", "pff", "phew", "scream", "shout", "shriek", "sigh", "sighs",
    "sneeze", "snicker", "snort", "sob", "throat-clearing", "tsk", "whimper", "whispers",
    "whispering", "yawn", "short pause", "long pause",
})

MAX_SEGMENTS = 4
MAX_STYLE = 60
MAX_TAGS = 12
PLAIN_STYLE = "lively, playful storyteller"
EXAMPLE_STYLE = "clear, a little slower"

TAG = re.compile(r"<([^<>]*)>")

# The cartoon's keywords and the Polish word, recorded before the story in the same request
# (one request per card: the free tier allows ten a day). Each is a one-word sentence and a
# long pause, so voice/clips.py can find it by the silence after it. Tune these after
# listening to a real recording.
KEYWORD_TEXT = "{word}. <long pause>"
KEYWORD_STYLE = "clear and bright, unhurried"
POLISH_TEXT = KEYWORD_TEXT
POLISH_STYLE = "clear, a little slower"


class ScriptRefused(ValueError):
    """The script would not read the story exactly as written."""


def strip_tags(text: str) -> str:
    """The text without any <...> run (allowed tag or not)."""
    return TAG.sub("", text)


def collapse(text: str) -> str:
    return " ".join(text.split())


def _tag_name(inside: str) -> str:
    return collapse(inside).lower()


def remove_unknown_tags(text: str) -> str:
    """Keep the allowed tags (written the documented way), drop every other <...>."""

    def keep(match: re.Match[str]) -> str:
        name = _tag_name(match.group(1))
        return f"<{name}>" if name in TAGS else ""

    return TAG.sub(keep, text)


def tags_in(text: str) -> list[str]:
    return [_tag_name(m.group(1)) for m in TAG.finditer(text)]


def _cut_style(style: str) -> str:
    style = collapse(strip_tags(style))
    if len(style) <= MAX_STYLE:
        return style
    head = style[: MAX_STYLE + 1]
    cut = head.rsplit(" ", 1)[0] if " " in head else style[:MAX_STYLE]
    return cut.rstrip(" ,;:")


def _inside_a_word(text: str) -> bool:
    """A tag with a letter or digit right on both sides, as in CA<gasp>NE."""
    for match in TAG.finditer(text):
        before = text[match.start() - 1] if match.start() > 0 else ""
        after = text[match.end()] if match.end() < len(text) else ""
        if before.isalnum() and after.isalnum():
            return True
    return False


def validate(story: str, segments: Any) -> list[dict[str, str]]:
    """The script made safe to send, or ScriptRefused.

    Unknown tags are removed, not refused, and a style that is too long is cut at a word.
    Refused: no segments or more than four, an empty segment, a tag inside a word, more
    than twelve tags, and any change to the story's words, letters, capitals or punctuation
    (differences in spacing do not count).
    """
    if not isinstance(segments, list) or not 1 <= len(segments) <= MAX_SEGMENTS:
        raise ScriptRefused("a script has 1 to 4 segments")
    clean: list[dict[str, str]] = []
    for item in segments:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            raise ScriptRefused("every segment needs a text")
        style = item.get("style")
        style = style if isinstance(style, str) else ""
        text = collapse(remove_unknown_tags(item["text"]))
        if not collapse(strip_tags(text)):
            raise ScriptRefused("a segment has no words")
        if _inside_a_word(text):
            raise ScriptRefused("a tag sits inside a word")
        # Each segment is sent on its own, so a bracket left over (a tag cut between two
        # segments, as in "Ciao <banana" + "split> mondo") would be read aloud.
        if any(mark in strip_tags(text) for mark in "<>"):
            raise ScriptRefused("a segment has a stray angle bracket")
        clean.append({"text": text, "style": _cut_style(style)})
    tags = sum(len(tags_in(s["text"])) for s in clean)
    if tags > MAX_TAGS:
        raise ScriptRefused(f"{tags} tags, at most {MAX_TAGS}")
    heard = collapse(" ".join(strip_tags(s["text"]) for s in clean))
    if heard != collapse(story):
        raise ScriptRefused("the words differ from the story")
    return clean


def plain(story: str) -> list[dict[str, str]]:
    """The fallback: the story as it is, in one segment. Angle brackets in the story itself
    are dropped too, since an unknown tag must never reach the voice."""
    return [{"text": collapse(remove_unknown_tags(story)), "style": PLAIN_STYLE}]


def script_or_plain(story: str, segments: Any) -> tuple[list[dict[str, str]], str | None]:
    """(script, None) when the script passes, else (the plain fallback, the reason)."""
    try:
        return validate(story, segments), None
    except ScriptRefused as exc:
        return plain(story), str(exc)


def full_script(
    segments: list[dict[str, str]], example_pl: str | None = None, example_translation: str | None = None
) -> list[dict[str, str]]:
    """The story's segments, then the Polish example and its translation, each after a
    short pause. Both examples are optional."""
    full = [dict(s) for s in segments]
    for text, style in ((example_pl, EXAMPLE_STYLE), (example_translation, "")):
        text = collapse(remove_unknown_tags(text or ""))
        if text:
            full.append({"text": f"<short pause> {text}", "style": style})
    return full


def count_tags(segments: list[dict[str, str]]) -> int:
    return sum(len(tags_in(s["text"])) for s in segments)


def speakable(text: str) -> str:
    """A keyword as the cartoon says it (sound.js speakable): "bava (drool)" -> "bava",
    "POLLO" -> "Pollo" (some voices spell out a word written in capitals)."""
    t = collapse(strip_tags(re.sub(r"\s*\(.*?\)\s*", " ", str(text))).replace("<", "").replace(">", ""))
    if any(c.islower() for c in t):
        return t
    return t[:1] + t[1:].lower()


def _one_word_sentence(template: str, word: str) -> str:
    word = word.rstrip(" .")
    if word.endswith(("!", "?", "…")):  # it ends its own sentence
        template = template.replace("{word}.", "{word}")
    return template.replace("{word}", word)


def lead_segments(keywords: list[str], word: str) -> list[dict[str, str]]:
    """The items read before the story: each keyword alone, then the Polish word."""
    lead = [
        {"text": _one_word_sentence(KEYWORD_TEXT, speakable(k)), "style": KEYWORD_STYLE} for k in keywords
    ]
    lead.append({"text": _one_word_sentence(POLISH_TEXT, speakable(word)), "style": POLISH_STYLE})
    return lead
