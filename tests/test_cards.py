"""The keyword chain: it must spell the whole Polish word, in order, leaving nothing out."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from companion import db
from companion.polish import art
from companion.polish.cards import MAX_SOUND_PARTS, WordCard

from conftest import TODAY, card


def chain(*pairs):
    return [{"part": part, "keyword": keyword} for part, keyword in pairs]


def test_a_chain_that_spells_the_word_is_kept_and_named():
    parts = chain(("ła", "UÈ"), ("pów", "POUF"), ("ka", "CASA"))
    saved = WordCard.model_validate(card("łapówka", sound_alike="", sound_parts=parts))
    assert [p.keyword for p in saved.sound_parts] == ["UÈ", "POUF", "CASA"]
    assert saved.sound_alike == "UÈ + POUF + CASA"


@pytest.mark.parametrize(
    "word, parts",
    [
        ("wahać się", chain(("wa", "VACCA"), ("hać", "ACCIO"), ("się", "SCIENZA"))),  # space ignored
        ("Łapówka", chain(("ła", "UÈ"), ("PÓW", "POUF"), ("ka", "CASA"))),  # case ignored
    ],
)
def test_spaces_and_capitals_do_not_matter(word, parts):
    WordCard.model_validate(card(word, sound_parts=parts))


@pytest.mark.parametrize(
    "parts",
    [
        chain(("pów", "POUF")),  # only the stressed syllable: "ła" and "ka" left out
        chain(("ła", "UÈ"), ("ka", "CASA"), ("pów", "POUF")),  # wrong order
        chain(("la", "LAGO"), ("pow", "POUF"), ("ka", "CASA")),  # letters changed (ł, ó)
        chain(*[("ła", "UÈ")] * (MAX_SOUND_PARTS + 1)),  # too many parts
        [],  # no chain and no keyword at all
    ],
)
def test_a_chain_that_leaves_sounds_out_is_rejected(parts):
    with pytest.raises(ValidationError, match="sound_parts"):
        WordCard.model_validate(card("łapówka", sound_alike="", sound_parts=parts))


def test_the_chain_is_stored_and_sent_to_the_animator_in_order(conn):
    parts = chain(("ła", "UÈ"), ("pów", "POUF"), ("ka", "CASA"))
    saved = WordCard.model_validate(card("łapówka", sound_alike="", sound_parts=parts)).model_dump()
    db.add_card(conn, saved, TODAY)
    row = db.get_word(conn, "łapówka")
    assert json.loads(row["sound_parts"]) == parts and row["sound_alike"] == "UÈ + POUF + CASA"
    request = art.scene_request(row)
    assert request.index("1. UÈ") < request.index("2. POUF") < request.index("3. CASA")
    assert '(for the Polish chunk "pów")' in request


def test_an_older_card_without_a_chain_still_works(conn):
    old = card("kot")
    old.pop("sound_parts")
    db.add_card(conn, old, TODAY)
    row = db.get_word(conn, "kot")
    assert row["sound_parts"] is None
    assert art.keyword_chain(row) == [{"part": "kot", "keyword": "kot-ish"}]
