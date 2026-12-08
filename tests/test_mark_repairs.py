"""Marks the extension sends with a wrong detail: repaired and saved, not refused, and a
refusal that remains leaves a line in the log saying where, never what."""

from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient

from companion.web import MAX_INK_POINTS, create_app

from test_marks import INK, MARK, marks_url
from test_study import BROWSER, PAGE, FakeAgent, wait_ready

HALF = "\ud83d"  # the first half of 😀, as JavaScript leaves it when a cut falls inside
ELEMENT = {"tag": "img", "src": "https://example.org/a.png", "index": 2,
           "path": "main > figure:nth-of-type(1) > img", "dx": 5, "dy": 6, "w": 640}
STROKE = INK | {"anchor": INK["anchor"] | {"element": ELEMENT}}


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings, FakeAgent()), headers=BROWSER) as test_client:
        yield test_client


@pytest.fixture
def session_id(client):
    created = client.post("/api/study/sessions", json=PAGE).json()["id"]
    wait_ready(client, created)
    return created


def send(client, method, url, body):
    # As Chrome sends it: lone surrogates written as \udXXX escapes.
    return client.request(method, url, content=json.dumps(body), headers={"content-type": "application/json"})


def with_anchor(**change):
    return STROKE | {"anchor": STROKE["anchor"] | change}


def with_text(**change):
    return with_anchor(text=STROKE["anchor"]["text"] | change)


def with_element(**change):
    return with_anchor(element=ELEMENT | change)


def test_a_normal_text_mark_and_stroke_are_kept_as_sent(client, session_id, caplog):
    caplog.set_level(logging.INFO, logger="companion.web")
    mark = client.post(marks_url(session_id), json=MARK | {"note": "why? 😀"}).json()
    assert (mark["quote"], mark["anchor"], mark["note"]) == (MARK["quote"], MARK["anchor"], "why? 😀")
    stroke = client.post(marks_url(session_id), json=STROKE)
    assert stroke.status_code == 201, stroke.text
    anchor = stroke.json()["anchor"]
    assert anchor == STROKE["anchor"] | {"surface": "page"}
    assert "fixes" not in stroke.json() and "fixes" not in mark
    assert not [r for r in caplog.records if r.name == "companion.web"]


# Every refusal the extension could run into, from the investigation: the bad part is
# dropped (or cut), the stroke is saved.
@pytest.mark.parametrize(
    "body, dropped",
    [
        (with_element(w=0), "element"),  # a media element under 0.05px wide
        (with_element(w=100_000.1), "element"),
        (with_element(w=200_000, dx=100_120), "element"),
        (with_element(index=-1), "element"),  # a prefixed <svg:svg>
        (with_element(index=100_001), "element"),
        (with_element(index=3.5), "element"),
        (with_element(dx=None), "element"),
        (with_element(dy=1_500_000), "element"),
        (with_element(tag=""), "element"),
        (with_anchor(element="img"), "element"),
        (with_text(h=0), "text"),
        (with_text(h=2000.1), "text"),
        (with_text(h=2325), "text"),  # font-size 2100px
        (with_text(exact=""), "text"),
        (with_text(at=81), "text"),
        (with_text(at=2.5), "text"),
        (with_text(dx=None), "text"),
        (with_text(dy=1e7), "text"),
    ],
)
def test_a_bad_hint_is_dropped_and_the_stroke_kept(client, session_id, caplog, body, dropped):
    caplog.set_level(logging.INFO, logger="companion.web")
    saved = client.post(marks_url(session_id), json=body)
    assert saved.status_code == 201, saved.text
    anchor = saved.json()["anchor"]
    kept = "text" if dropped == "element" else "element"
    assert dropped not in anchor and kept in anchor
    assert anchor["points"] == INK["anchor"]["points"] and anchor["doc"] == INK["anchor"]["doc"]
    [line] = [r for r in caplog.records if r.name == "companion.web"]
    assert line.levelname == "WARNING" and f"anchor.{dropped} dropped" in line.getMessage()
    assert session_id[-6:] in line.getMessage()


def test_over_long_strings_are_cut(client, session_id, caplog):
    caplog.set_level(logging.INFO, logger="companion.web")
    body = with_anchor(
        text=STROKE["anchor"]["text"] | {"exact": "w" * 81, "prefix": "a" * 150 + "b" * 100,
                                         "suffix": "c" * 100 + "d" * 150},
        element=ELEMENT | {"tag": "t" * 41, "path": "p" * 1001, "src": "s" * 2001},
    ) | {"quote": "q" * 1001}
    saved = client.post(marks_url(session_id), json=body)
    assert saved.status_code == 201, saved.text
    mark = saved.json()
    text, element = mark["anchor"]["text"], mark["anchor"]["element"]
    assert len(mark["quote"]) == 1000
    assert text["exact"] == "w" * 80
    assert text["prefix"] == "a" * 100 + "b" * 100  # the text next to the word is kept
    assert text["suffix"] == "c" * 100 + "d" * 100
    assert (element["tag"], element["path"], element["src"]) == ("t" * 40, "p" * 1000, "s" * 2000)
    [line] = [r.getMessage() for r in caplog.records if r.name == "companion.web"]
    assert "quote cut" in line and "anchor.element.src cut" in line


@pytest.mark.parametrize("count", [MAX_INK_POINTS + 1, 2600])
def test_too_many_points_are_thinned_evenly(client, session_id, count):
    points = [v for i in range(count) for v in (i, -i, 0.5)]
    saved = client.post(marks_url(session_id), json=with_anchor(points=points))
    assert saved.status_code == 201, saved.text
    kept = saved.json()["anchor"]["points"]
    assert len(kept) == 3 * MAX_INK_POINTS
    assert kept[:3] == [0, 0, 0.5] and kept[-3:] == [count - 1, 1 - count, 0.5]
    xs = kept[0::3]
    assert xs == sorted(set(xs))  # in order, none twice


def test_bad_points_are_dropped_if_good_ones_remain(client, session_id):
    points = [0, 0, 0.5, None, 1, 0.5, 2e6, 1, 0.5, "x", 1, 1, True, 1, 1, 3, 4, 0.6]
    saved = client.post(marks_url(session_id), json=with_anchor(points=points))
    assert saved.status_code == 201, saved.text
    assert saved.json()["anchor"]["points"] == [0, 0, 0.5, 3, 4, 0.6]


def test_width_and_window_width_are_clamped(client, session_id):
    thin = client.post(marks_url(session_id), json=with_anchor(width=0)).json()["anchor"]
    bold = client.post(marks_url(session_id), json=with_anchor(width=41)).json()["anchor"]
    assert (thin["width"], bold["width"]) == (0.5, 40)
    wide = with_anchor(doc={"x": 1, "y": 2, "vw": 100_001})
    assert client.post(marks_url(session_id), json=wide).json()["anchor"]["doc"] == {"x": 1, "y": 2, "vw": 0}


def test_a_stroke_far_down_a_very_long_page_is_kept(client, session_id):
    deep = with_anchor(doc={"x": 120, "y": 1_503_326, "vw": 1280})
    saved = client.post(marks_url(session_id), json=deep)
    assert saved.status_code == 201, saved.text
    assert saved.json()["anchor"]["doc"]["y"] == 1_503_326


def test_strokes_on_the_saved_copy_are_accepted(client, session_id):
    saved = client.post(marks_url(session_id), json=with_anchor(surface="copy"))
    assert saved.status_code == 201 and saved.json()["anchor"]["surface"] == "copy"


@pytest.mark.parametrize(
    "body, detail",
    [
        ({k: v for k, v in INK.items() if k != "anchor"}, "The stroke has no points and no place on the page."),
        (with_anchor(points=[]), "The stroke has no usable points."),
        (with_anchor(points=None), "The stroke's points are not usable."),
        (with_anchor(points=[0, 0]), "The stroke's points are not usable."),
        (with_anchor(points=[0, 0, 0.5, 1]), "The stroke's points are not usable."),
        (with_anchor(points=[None, 0, 0.5]), "The stroke has no usable points."),
        (with_anchor(points=[1e7, 0, 0.5]), "The stroke has no usable points."),
        (with_anchor(doc=None), "The stroke has no place on the page."),
        (with_anchor(doc={"x": None, "y": 3}), "The stroke has no place on the page."),
        (with_anchor(doc={"x": 1}), "The stroke has no place on the page."),
    ],
)
def test_what_cannot_be_a_stroke_is_refused_in_words(client, session_id, caplog, body, detail):
    refused = client.post(marks_url(session_id), json=body)
    assert refused.status_code == 422 and refused.json() == {"detail": detail}
    [line] = [r for r in caplog.records if r.name == "companion.web"]
    assert line.levelname == "WARNING" and detail in line.getMessage()
    assert client.get(marks_url(session_id)).json() == []


# ---------- half an emoji ----------


@pytest.mark.parametrize(
    "body, where",
    [
        (with_text(exact="pores" + HALF), ("anchor", "text", "exact")),
        (with_text(prefix=HALF + "tiny "), ("anchor", "text", "prefix")),
        (with_text(suffix=" called 😀" + HALF), ("anchor", "text", "suffix")),
        (with_element(path="main > " + HALF), ("anchor", "element", "path")),
        (with_element(src="https://example.org/" + HALF), ("anchor", "element", "src")),
        (with_element(tag="img" + HALF), ("anchor", "element", "tag")),
        (STROKE | {"quote": "tiny 😀" + HALF}, ("quote",)),
        (STROKE | {"note": "n" + HALF}, ("note",)),
        (MARK | {"quote": "Plants 😀" + HALF}, ("quote",)),
        (MARK | {"anchor": {"prefix": "\ude00x", "suffix": "y" + HALF}}, ("anchor", "prefix")),
        (MARK | {"note": "why" + HALF}, ("note",)),
    ],
)
def test_half_an_emoji_is_dropped_not_a_server_error(client, session_id, body, where):
    saved = send(client, "POST", marks_url(session_id), body)
    assert saved.status_code == 201, saved.text
    value = saved.json()
    for key in where:
        value = value[key]
    assert HALF not in value and "\ude00" not in value
    for mark in client.get(marks_url(session_id)).json():
        assert not any(0xD800 <= ord(c) <= 0xDFFF for c in json.dumps(mark, ensure_ascii=False))


def test_half_an_emoji_in_a_changed_note(client, session_id):
    mark_id = client.post(marks_url(session_id), json=MARK).json()["id"]
    changed = send(client, "PATCH", marks_url(session_id, mark_id), {"note": "see 😀" + HALF})
    assert changed.status_code == 200 and changed.json()["note"] == "see 😀"


def test_a_refusal_that_has_half_an_emoji_is_still_answered(client, session_id):
    refused = send(client, "POST", marks_url(session_id), MARK | {"color": "red" + HALF})
    assert refused.status_code == 422


# ---------- refusals in the log ----------


def test_a_refused_mark_is_logged_without_its_text(client, session_id, caplog):
    secret = "my private note"
    refused = client.post(marks_url(session_id), json=MARK | {"quote": secret * 400, "color": "red"})
    assert refused.status_code == 422
    assert isinstance(refused.json()["detail"], list)  # as FastAPI makes it
    mark_id = client.post(marks_url(session_id), json=MARK).json()["id"]
    assert client.patch(marks_url(session_id, mark_id), json={"note": secret * 300}).status_code == 422
    assert client.post(marks_url(session_id), json=with_anchor(surface="elsewhere")).status_code == 422

    post, patch, ink = [r.getMessage() for r in caplog.records if r.name == "companion.web"]
    assert all(r.levelname == "WARNING" for r in caplog.records if r.name == "companion.web")
    assert all(f"...{session_id[-6:]}" in line and secret not in line for line in (post, patch, ink))
    assert ", text:" in post and "body.text.quote: string_too_long" in post and "body.text.color: literal_error" in post
    assert ", change:" in patch and "body.note: string_too_long" in patch
    assert ", ink:" in ink and "body.ink.anchor.surface: literal_error" in ink and "elsewhere" not in ink


def test_an_empty_quote_is_still_refused_in_words(client, session_id, caplog):
    for quote in ("   ", "\x1c\x85"):
        refused = client.post(marks_url(session_id), json={"quote": quote})
        assert refused.json() == {"detail": "The marked text is empty."}
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 2


def test_other_refusals_are_not_logged_as_marks(client, caplog):
    assert client.post("/api/study/sessions", json={}).status_code == 422
    assert not [r for r in caplog.records if r.name == "companion.web"]


# ---------- hostile bodies: a clean answer, never a server error ----------

BIG = "1" + "0" * 400  # a JSON integer too big for a float


def test_integers_too_big_for_a_float_are_not_a_server_error(client, session_id):
    url = marks_url(session_id)
    body = json.dumps(STROKE)
    point = send_raw(client, url, body.replace('"points": [', f'"points": [{BIG}, 1, 0, ', 1))
    assert point.status_code == 201 and point.json()["anchor"]["points"] == INK["anchor"]["points"]
    width = send_raw(client, url, body.replace('"width": 3', f'"width": {BIG}'))
    assert width.status_code == 201 and width.json()["anchor"]["width"] == 40
    vw = send_raw(client, url, body.replace('"vw": 1280', f'"vw": {BIG}'))
    assert vw.status_code == 201 and vw.json()["anchor"]["doc"]["vw"] == 0
    assert send_raw(client, url, body.replace('"x": 120', f'"x": {BIG}')).status_code == 422


def test_deeply_nested_junk_is_not_a_server_error(client, session_id):
    url = marks_url(session_id)
    junk = "[" * 3000 + "]" * 3000
    body = json.dumps(STROKE)
    ignored = send_raw(client, url, body[:-1] + f', "junk": {junk}}}')
    assert ignored.status_code == 201, ignored.text
    hint = send_raw(client, url, body.replace('"text": {', f'"text": {{"junk": {junk}, ', 1))
    assert hint.status_code == 201 and "text" in hint.json()["anchor"]
    quote = send_raw(client, url, body[:-1] + f', "quote": {junk}}}')
    assert quote.status_code == 422 and quote.json()["detail"][0]["loc"] == ["body", "ink", "quote"]


def test_a_missing_width_is_the_fine_pen(client, session_id):
    anchor = {k: v for k, v in STROKE["anchor"].items() if k != "width"}
    for body in (STROKE | {"anchor": anchor}, with_anchor(width=None)):
        saved = client.post(marks_url(session_id), json=body)
        assert saved.status_code == 201 and saved.json()["anchor"]["width"] == 2.5


@pytest.mark.parametrize("hint", ["text", "element"])
@pytest.mark.parametrize("value", ["a string", [1, 2], 0, False, {}, {"exact": {"a": [1]}, "tag": [1]}])
def test_a_hint_of_the_wrong_shape_is_left_out(client, session_id, hint, value):
    saved = client.post(marks_url(session_id), json=with_anchor(**{hint: value}))
    assert saved.status_code == 201, saved.text
    assert hint not in saved.json()["anchor"]
    assert hint not in client.get(marks_url(session_id)).json()[-1]["anchor"]


def test_a_stroke_of_absurdly_many_points_is_refused(client, session_id):
    points = [1.0, 2.0, 0.5] * (10 * MAX_INK_POINTS + 1)
    refused = client.post(marks_url(session_id), json=with_anchor(points=points))
    assert refused.status_code == 422 and refused.json() == {"detail": "The stroke has too many points."}


def test_a_session_id_cannot_break_the_log_line(client, caplog):
    client.post("/api/study/sessions/ab%0Acd/marks", json={"quote": 5})
    lines = [r.getMessage() for r in caplog.records if r.name == "companion.web"]
    assert lines and all("\n" not in line for line in lines)


def send_raw(client, url, text):
    return client.request("POST", url, content=text, headers={"content-type": "application/json"})
