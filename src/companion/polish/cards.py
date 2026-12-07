"""The word card: what Claude must produce for each word, and the tool it produces it through.

`save_word_card` is a *strict* tool: with `strict: True` the API guarantees the arguments
match the JSON schema below (every required field present, correct types, part_of_speech
from the enum). That is the structured output of this pipeline. Strict schemas cannot
express everything (for example "not an empty string"), so `WordCard` checks the rest
in code before anything is stored.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

PartOfSpeech = Literal[
    "noun", "verb", "adjective", "adverb", "preposition", "conjunction", "phrase", "other"
]
PARTS_OF_SPEECH = list(PartOfSpeech.__args__)


class WordCard(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    polish: str
    translation: str
    part_of_speech: PartOfSpeech
    example_pl: str
    example_translation: str
    sound_alike: str
    sound_alike_language: str
    scene: str
    image_prompt: str

    @field_validator(
        "polish",
        "translation",
        "example_pl",
        "example_translation",
        "sound_alike",
        "sound_alike_language",
        "scene",
        "image_prompt",
    )
    @classmethod
    def _not_empty(cls, value: str) -> str:
        if not value:
            raise ValueError("must not be empty")
        return value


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
            "sound_alike": {
                "type": "string",
                "description": (
                    "The keyword for the mnemonic: a word or short phrase the learner "
                    "already knows, in one of their mnemonic languages, that sounds like "
                    "the Polish word or its stressed part. It does not need to share the "
                    "meaning."
                ),
            },
            "sound_alike_language": {
                "type": "string",
                "description": "The language of sound_alike, for example Italian.",
            },
            "scene": {
                "type": "string",
                "description": (
                    "An absurd, exaggerated scene of one or two short sentences, in the "
                    "learner's language, in which the sound_alike keyword (in CAPITALS) "
                    "causes, suffers or performs the word's meaning, and the meaning is the "
                    "unmistakable outcome: someone seeing only the scene would name exactly "
                    "this meaning, not a neighbouring one."
                ),
            },
            "image_prompt": {
                "type": "string",
                "description": (
                    "Art direction for the animator, in English: the three beats (the "
                    "setup, how the sound-alike bursts in, the punchline that shows the "
                    "meaning), the characters, the setting, the colours and the mood."
                ),
            },
        },
        "required": [
            "polish",
            "translation",
            "part_of_speech",
            "example_pl",
            "example_translation",
            "sound_alike",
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
