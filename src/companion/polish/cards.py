"""The word card: what Claude must produce for each word, and the tool it produces it through.

`save_word_card` is a *strict* tool: with `strict: True` the API guarantees the arguments
match the JSON schema below (every required field present, correct types, part_of_speech
from the enum). That is the structured output of this pipeline. Strict schemas cannot
express everything (for example "not an empty string"), so `WordCard` checks the rest
in code before anything is stored.
"""

from __future__ import annotations

import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PartOfSpeech = Literal[
    "noun", "verb", "adjective", "adverb", "preposition", "conjunction", "phrase", "other"
]
PARTS_OF_SPEECH = list(PartOfSpeech.__args__)


MAX_SOUND_PARTS = 4


def _letters(text: str) -> str:
    """The word's letters only, to compare a sound chain with the word it must spell."""
    return "".join(ch for ch in unicodedata.normalize("NFC", text).lower() if ch.isalpha())


class SoundPart(BaseModel):
    """One spoken chunk of the Polish word and the keyword that sounds like it."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    part: str
    keyword: str

    @field_validator("part", "keyword")
    @classmethod
    def _not_empty(cls, value: str) -> str:
        if not value:
            raise ValueError("must not be empty")
        return value


class WordCard(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    polish: str
    translation: str
    part_of_speech: PartOfSpeech
    example_pl: str
    example_translation: str
    # The keyword chain: the whole word split into spoken chunks, in order, each with a
    # sound-alike. sound_alike is the chain written as one line ("UÈ + POUF + CASA").
    sound_parts: list[SoundPart] = Field(default_factory=list)
    sound_alike: str = ""
    sound_alike_language: str
    scene: str
    image_prompt: str

    @field_validator(
        "polish",
        "translation",
        "example_pl",
        "example_translation",
        "sound_alike_language",
        "scene",
        "image_prompt",
    )
    @classmethod
    def _not_empty(cls, value: str) -> str:
        if not value:
            raise ValueError("must not be empty")
        return value

    @model_validator(mode="after")
    def _chain_spells_the_whole_word(self) -> "WordCard":
        if not self.sound_parts:
            if not self.sound_alike:
                raise ValueError("sound_parts must not be empty")
            return self  # an older single-keyword card
        if len(self.sound_parts) > MAX_SOUND_PARTS:
            raise ValueError(f"sound_parts: at most {MAX_SOUND_PARTS} parts; join short syllables")
        joined = "".join(p.part for p in self.sound_parts)
        if _letters(joined) != _letters(self.polish):
            raise ValueError(
                f"sound_parts must spell the whole word, in order, leaving nothing out: the parts "
                f"join to '{joined}' but the word is '{self.polish}'. Split every sound of the "
                "word into parts and give each one a keyword."
            )
        if not self.sound_alike:
            self.sound_alike = " + ".join(p.keyword for p in self.sound_parts)
        return self


SAVE_WORD_CARD_TOOL = {
    "name": "save_word_card",
    "description": (
        "Save one new Polish vocabulary card to the learner's deck. Call it once per word; "
        "several calls in the same turn are fine. The result says how many cards are saved "
        "so far, or returns an error if the word cannot be accepted (for example because "
        "the learner already has it), in which case choose a different word."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "polish": {
                "type": "string",
                "description": (
                    "The word in its dictionary form: nominative singular for nouns, "
                    "infinitive for verbs, masculine nominative singular for adjectives."
                ),
            },
            "translation": {
                "type": "string",
                "description": (
                    "Short translation in the learner's language, the most common meaning "
                    "first (the one the scene shows)."
                ),
            },
            "part_of_speech": {"type": "string", "enum": PARTS_OF_SPEECH},
            "example_pl": {
                "type": "string",
                "description": "One short, natural Polish sentence that uses the word.",
            },
            "example_translation": {
                "type": "string",
                "description": "The example sentence in the learner's language.",
            },
            "sound_parts": {
                "type": "array",
                "description": (
                    "The keyword chain: the whole Polish word, as pronounced, split in order "
                    "into its spoken chunks (usually syllables, at most 4), each with a "
                    "keyword that sounds like it. Joined together the parts must spell the "
                    "whole word exactly, leaving no letter out: łapówka -> ła + pów + ka."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "part": {
                            "type": "string",
                            "description": "This chunk of the Polish word, in Polish letters (ła).",
                        },
                        "keyword": {
                            "type": "string",
                            "description": (
                                "A concrete, easy-to-picture word in one of the learner's "
                                "mnemonic languages that sounds like this chunk read the "
                                "Polish way (ła sounds like 'wa'). Never a translation of "
                                "the meaning."
                            ),
                        },
                    },
                    "required": ["part", "keyword"],
                    "additionalProperties": False,
                },
            },
            "sound_alike_language": {
                "type": "string",
                "description": "The language of the keywords, for example Italian.",
            },
            "scene": {
                "type": "string",
                "description": (
                    "One absurd scene of two or three short sentences, in the learner's "
                    "language, round one central figure: every keyword of sound_parts is "
                    "part of that figure or of what it does (each in CAPITALS, in the same "
                    "order), never a relay of things knocking into each other. It ends on "
                    "a punchline that is the word's meaning: someone seeing only the story "
                    "would name exactly this meaning, not a neighbouring one."
                ),
            },
            "image_prompt": {
                "type": "string",
                "description": (
                    "Art direction for the animator, in English: the one scene and its main "
                    "character, how each keyword joins it, in order, the punchline that "
                    "shows the meaning, the setting, the colours and the mood."
                ),
            },
        },
        "required": [
            "polish",
            "translation",
            "part_of_speech",
            "example_pl",
            "example_translation",
            "sound_parts",
            "sound_alike_language",
            "scene",
            "image_prompt",
        ],
        "additionalProperties": False,
    },
}

# The same card, asked for as structured output on the Claude plan (several at once).
CARDS_SCHEMA = {
    "type": "object",
    "properties": {"cards": {"type": "array", "items": SAVE_WORD_CARD_TOOL["input_schema"]}},
    "required": ["cards"],
    "additionalProperties": False,
}
