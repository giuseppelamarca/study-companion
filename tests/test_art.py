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
    assert 'Sound-alike keyword: "kot-ish" (Italian)' in request["messages"][0]["content"]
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
