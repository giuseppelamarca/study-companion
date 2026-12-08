from __future__ import annotations

import json
from dataclasses import replace

import pytest

from companion import costs, db
from companion.polish import art
from companion.polish.svgsafe import UnsafeSvg, sanitize

from conftest import TODAY, FakeClient, card, response, text

GOOD_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300" width="400" height="300">'
    "<style>@keyframes bob{50%{transform:translateY(-6px)}} .cat{animation:bob 2s infinite}"
    "</style><defs><radialGradient id='g'><stop offset='0' stop-color='#fff'/></radialGradient>"
    "</defs><rect width='400' height='300' fill='url(#g)'/>"
    "<circle class='cat' cx='200' cy='150' r='40' fill='orange'>"
    "<animate attributeName='r' values='40;44;40' dur='2s' repeatCount='indefinite'/></circle>"
    "<use href='#g'/></svg>"
)


def test_sanitize_keeps_drawing_and_animation():
    out = sanitize(GOOD_SVG)
    for kept in ("@keyframes", "<circle", "<animate", "url(#g)", 'viewBox="0 0 400 300"', 'href="#g"'):
        assert kept in out
    assert out.startswith('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300">')
    assert "ns0:" not in out


@pytest.mark.parametrize(
    "bad, gone",
    [
        ("<script>alert(1)</script>", "alert"),
        ("<foreignObject><div>x</div></foreignObject>", "foreignObject"),
        ("<image href='https://evil.example/x.png'/>", "evil"),
        ("<a href='javascript:alert(1)'><rect/></a>", "javascript"),
        ("<rect onload='alert(1)' onclick='x()'/>", "alert"),
        ("<use href='https://evil.example/s.svg#x'/>", "evil"),
        ("<rect style='fill:url(https://evil.example/t)'/>", "evil"),
        ("<style>@import url(https://evil.example/c.css);</style>", "evil"),
        ("<set attributeName='href' to='javascript:alert(1)'/>", "javascript"),
        ("<!-- secret --><rect/>", "secret"),
    ],
)
def test_sanitize_removes_dangerous_parts(bad, gone):
    out = sanitize(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">{bad}</svg>')
    assert gone not in out
    assert out.startswith("<svg")


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "not xml at all",
        '<svg viewBox="0 0 1 1"/>',  # no SVG namespace
        '<svg xmlns="http://www.w3.org/2000/svg"/>',  # no viewBox
        '<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaa">]><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1">&a;</svg>',
        '<html xmlns="http://www.w3.org/1999/xhtml"/>',
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1">' + "<g/>" * 60_000 + "</svg>",
    ],
)
def test_sanitize_rejects_unusable_documents(bad):
    with pytest.raises(UnsafeSvg):
        sanitize(bad)


def art_response(svg=GOOD_SVG, alt="A cat bouncing.", **kw):
    kw.setdefault("stop_reason", "end_turn")
    return response([text(json.dumps({"svg": svg, "alt": alt}))], **kw)


@pytest.fixture
def two_cards(conn):
    db.add_card(conn, card("kot"), TODAY)
    db.add_card(conn, card("pies"), TODAY)
    return conn


def test_draw_missing_saves_clean_pictures_and_caches_the_rules(two_cards, settings):
    client = FakeClient([art_response(), art_response(svg=GOOD_SVG.replace("orange", "<bad"))])

    result = art.draw_missing(two_cards, client, settings, TODAY, day=TODAY)

    assert result.drawn == ["kot"] and "pies" in result.failed  # broken XML is skipped
    row = db.get_word(two_cards, "kot")
    assert row["image_path"] == f"polish/{row['id']}.svg" and row["image_alt"] == "A cat bouncing."
    saved = (settings.data_dir / "images" / row["image_path"]).read_text()
    assert saved.startswith("<svg") and "@keyframes" in saved
    assert db.get_word(two_cards, "pies")["image_path"] is None  # retried next time

    request = client.requests[0]
    assert request["model"] == "claude-opus-5-5"
    assert request["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert request["output_config"]["effort"] == "medium"
    assert request["fallbacks"] == "default"
    assert "tool_choice" not in request
    assert '1. KOT-ISH  (for the Polish chunk "kot")' in request["messages"][0]["content"]
    jobs = [r["job"] for r in two_cards.execute("SELECT job FROM usage_log")]
    assert jobs == ["polish-art", "polish-art"]

    # Only the card without a picture is drawn again.
    again = FakeClient([art_response()])
    assert art.draw_missing(two_cards, again, settings, TODAY).drawn == ["pies"]


def test_refusal_and_truncation_are_failures_not_crashes(two_cards, settings):
    client = FakeClient(
        [art_response(stop_reason="refusal"), art_response(stop_reason="max_tokens")]
    )
    result = art.draw_missing(two_cards, client, settings, TODAY)
    assert result.drawn == [] and set(result.failed) == {"kot", "pies"}


def test_budget_stops_drawing(two_cards, settings):
    client = FakeClient([art_response(inp=0, out=50_000)])  # $1.00 at $20 per million
    with pytest.raises(costs.BudgetExceeded):
        art.draw_missing(two_cards, client, replace(settings, daily_budget_usd=1.0), TODAY)
    assert len(client.requests) == 1


# ---------- the cartoon's soundtrack ----------

SOUNDTRACK = {
    "ambience": "sea",
    "effects": [
        {"at": 2.0, "sound": "crash"},
        {"at": 0.5, "sound": "whoosh"},
        {"at": 3.0, "sound": "explode_the_page"},  # not a known sound: dropped
        {"at": 99, "sound": "tada"},  # clamped to the cartoon's length
        {"at": "soon", "sound": "pop"},  # not a time: dropped
    ],
    "keywords_at": [1.8, 3.2],
    "word_at": 4.6,
}


def test_soundtrack_keeps_only_known_sounds_and_sensible_times():
    track = art.clean_soundtrack(SOUNDTRACK)
    assert track == {
        "ambience": "sea",
        "effects": [{"at": 0.5, "sound": "whoosh"}, {"at": 2.0, "sound": "crash"}, {"at": 12.0, "sound": "tada"}],
        "keywords_at": [1.8, 3.2],
        "word_at": 4.6,
    }
    older = art.clean_soundtrack({"ambience": "sea", "effects": [], "keyword_at": 2.5, "word_at": 5})
    assert older["keywords_at"] == [2.5]  # a single-keyword soundtrack still plays
    many = {"ambience": "disco", "effects": [{"at": i / 10, "sound": "pop"} for i in range(30)]}
    cleaned = art.clean_soundtrack(many)
    assert cleaned["ambience"] == "none" and len(cleaned["effects"]) == art.MAX_EFFECTS
    for useless in (None, "loud", [], {"ambience": "none", "effects": []}):
        assert art.clean_soundtrack(useless) is None


def test_soundtrack_is_stored_with_the_picture(two_cards, settings):
    client = FakeClient([art_response(), art_response()])
    client._responses[0].content[0].text = json.dumps(
        {"svg": GOOD_SVG, "alt": "A cat.", "soundtrack": SOUNDTRACK}
    )
    art.draw_missing(two_cards, client, settings, TODAY)
    stored = json.loads(db.get_word(two_cards, "kot")["image_sound"])
    assert stored["ambience"] == "sea" and [e["sound"] for e in stored["effects"]] == ["whoosh", "crash", "tada"]
    assert db.get_word(two_cards, "pies")["image_sound"] is None  # no soundtrack: a silent cartoon


def test_the_request_asks_for_a_soundtrack_from_the_known_sounds():
    schema = art.OUTPUT_FORMAT["schema"]
    assert "soundtrack" in schema["required"]
    track = schema["properties"]["soundtrack"]
    assert track["properties"]["ambience"]["enum"] == art.AMBIENCES
    assert track["properties"]["effects"]["items"]["properties"]["sound"]["enum"] == art.EFFECTS
    assert "spoken aloud at its time in keywords_at" in " ".join(art.ART_SYSTEM_PROMPT.split())


def test_every_allowed_sound_exists_in_the_page_synthesiser():
    import re
    from pathlib import Path

    source = (Path(art.__file__).parents[1] / "static" / "sound.js").read_text()

    def keys(name):
        block = source.split(f"const {name} = {{", 1)[1].split("\n  };", 1)[0]
        return set(re.findall(r"^    (\w+): ", block, re.M))

    assert keys("EFFECTS") == set(art.EFFECTS)
    assert keys("AMBIENCES") == set(art.AMBIENCES)


def test_the_cartoon_builds_one_picture_instead_of_a_relay():
    rules = " ".join(art.ART_SYSTEM_PROMPT.split())
    assert "part of the main character" in rules
    assert "not a relay" in rules
    assert "sets off the next" not in rules
