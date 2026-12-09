"""The hidden voice script: it must read the story exactly, with only allowed tags."""

from __future__ import annotations

import pytest

from companion.voice import script
from companion.voice.script import ScriptRefused, validate

STORY = "Un LEONE enorme sta sdraiato in un NIDO. Quando il nido prende fuoco, non si alza!"


def seg(text, style="deadpan"):
    return {"text": text, "style": style}


def test_a_good_script_passes_with_its_tags_and_styles():
    segments = [
        seg("Un <short pause> LEONE enorme sta sdraiato in un NIDO.", "solemn documentary voice"),
        seg("<gasp> Quando il nido prende fuoco, non si alza! <laugh>", "breathless panic"),
    ]
    assert validate(STORY, segments) == segments
    assert script.count_tags(segments) == 3


def test_a_changed_word_a_lost_capital_or_punctuation_is_refused():
    with pytest.raises(ScriptRefused):
        validate(STORY, [seg(STORY.replace("enorme", "gigante"))])
    with pytest.raises(ScriptRefused):
        validate(STORY, [seg(STORY.replace("LEONE", "leone"))])
    with pytest.raises(ScriptRefused):
        validate(STORY, [seg(STORY.replace("!", "."))])
    with pytest.raises(ScriptRefused):
        validate(STORY, [seg(STORY + " Che ridere.")])
    with pytest.raises(ScriptRefused):  # reordered segments
        validate(STORY, [seg("Quando il nido prende fuoco, non si alza!"), seg(STORY.split(" Quando")[0])])
    with pytest.raises(ScriptRefused):  # a stage direction is spoken aloud
        validate(STORY, [seg("(whispering) " + STORY)])


def test_spacing_differences_are_accepted():
    segments = [seg("  Un LEONE enorme\nsta sdraiato   in un NIDO.  "), seg("Quando il nido prende fuoco,\tnon si alza!")]
    assert [s["text"] for s in validate(STORY, segments)] == [
        "Un LEONE enorme sta sdraiato in un NIDO.",
        "Quando il nido prende fuoco, non si alza!",
    ]


def test_unknown_tags_are_removed_not_refused():
    cleaned = validate(STORY, [seg("Un <boing> LEONE enorme sta sdraiato in un NIDO. <Gasp> Quando il nido "
                                   "prende fuoco, non si alza! <applause>")])
    assert cleaned[0]["text"] == (
        "Un LEONE enorme sta sdraiato in un NIDO. <gasp> Quando il nido prende fuoco, non si alza!"
    )
    assert script.tags_in(cleaned[0]["text"]) == ["gasp"]


def test_a_tag_inside_a_word_is_refused():
    with pytest.raises(ScriptRefused):
        validate(STORY, [seg(STORY.replace("LEONE", "LEO<gasp>NE"))])
    # Next to punctuation is fine.
    validate(STORY, [seg(STORY.replace("NIDO.", "NIDO.<gasp>"))])


def test_too_many_tags_empty_segments_and_bad_shapes_are_refused():
    words = STORY.split()
    with pytest.raises(ScriptRefused):
        validate(STORY, [seg(" ".join(f"<laugh> {w}" for w in words[:13]) + " " + " ".join(words[13:]))])
    twelve = " ".join(f"<laugh> {w}" for w in words[:12]) + " " + " ".join(words[12:])
    assert script.count_tags(validate(STORY, [seg(twelve)])) == 12
    with pytest.raises(ScriptRefused):
        validate(STORY, [seg(STORY), seg("<laugh>")])
    with pytest.raises(ScriptRefused):
        validate(STORY, [])
    with pytest.raises(ScriptRefused):
        validate(STORY, [seg(w) for w in ("Un", "LEONE", "enorme", "sta", "sdraiato")])
    with pytest.raises(ScriptRefused):
        validate(STORY, "Un LEONE")
    with pytest.raises(ScriptRefused):
        validate(STORY, [{"style": "x"}])


def test_a_long_style_is_cut_at_a_word_and_a_missing_one_is_empty():
    long = "warm and enthusiastic, then suddenly breathless with panic and very loud"
    out = validate(STORY, [{"text": STORY, "style": long}])[0]["style"]
    assert len(out) <= script.MAX_STYLE and long.startswith(out) and not out.endswith(" ")
    assert long[len(out)] == " "
    assert validate(STORY, [{"text": STORY}])[0]["style"] == ""


def test_the_fallback_reads_the_story_as_it_is():
    segments, reason = script.script_or_plain(STORY, [seg(STORY.replace("LEONE", "GATTO"))])
    assert reason and segments == [{"text": STORY, "style": script.PLAIN_STYLE}]
    assert script.script_or_plain(STORY, [seg(STORY)]) == ([seg(STORY)], None)
    # Angle brackets in the story itself never reach the voice.
    assert script.plain("Un <boing> LEONE <gasp>!")[0]["text"] == "Un LEONE <gasp>!"


def test_strip_tags_and_the_full_script_with_examples():
    assert script.strip_tags("a <gasp> b <x>c") == "a  b c"
    full = script.full_script([seg(STORY)], "Lew leży.", "Il leone è sdraiato.")
    assert full == [
        seg(STORY),
        {"text": "<short pause> Lew leży.", "style": script.EXAMPLE_STYLE},
        {"text": "<short pause> Il leone è sdraiato.", "style": ""},
    ]
    assert script.full_script([seg(STORY)], "", None) == [seg(STORY)]
    assert all(t in script.TAGS for t in ("short pause", "long pause", "throat-clearing", "heavy breath"))
    assert len(script.TAGS) == 40


def test_a_tag_cut_between_two_segments_cannot_hide_spoken_words():
    # Each segment is sent on its own: "Ciao <banana" + "split> mondo" would be read aloud.
    with pytest.raises(ScriptRefused):
        validate("Ciao mondo", [seg("Ciao <banana"), seg("split> mondo")])
    with pytest.raises(ScriptRefused):
        validate("Ciao mondo", [seg("Ciao > mondo")])
    # A real tag at the end of one segment and the start of the next is fine.
    assert validate("Ciao mondo", [seg("Ciao <gasp>"), seg("<laugh> mondo")])
