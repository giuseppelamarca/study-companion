"""The grammar tab: the lesson format and its checker, reviews, cartoons, the page API."""

from __future__ import annotations

import copy
import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from companion import db
from companion.polish import art, cards, content, grammar, subscription
from companion.web import create_app

from conftest import TODAY, FakeClient, response, text
from test_art import GOOD_SVG, SOUNDTRACK
from test_subscription import ScriptedAsk, plan  # noqa: F401  (plan is a fixture)

LESSON = {
    "id": "narzednik-singolare",
    "title": "Strumentale singolare (narzędnik)",
    "level": "A1",
    "summary": "Lo strumentale dice con chi o con che cosa: -em al maschile e neutro, -ą al femminile.",
    "explanation": "Si usa dopo z (con), per il mezzo e dopo być per dire che cosa si è.",
    "tables": [
        {
            "caption": "Strumentale singolare",
            "headers": ["", "nominativo", "strumentale"],
            "rows": [["maschile", "brat", "z bratem"], ["femminile", "siostra", "z siostrą"]],
        }
    ],
    "chain": [
        {"part": "-em", "keyword": "EMMA", "stands_for": "maschile e neutro"},
        {"part": "-ą", "keyword": "ONDA", "stands_for": "femminile"},
    ],
    "story": "Uno zaino si carica in spalla EMMA e con lei si tuffa in un'ONDA gigantesca: fa tutto CON qualcuno.",
    "art_direction": "Beach. A backpack scoops up a girl, both dive into a wave, then surf together.",
    "banner": "z kim? z czym? -em · -ą",
    "examples": [
        {"pl": "Piszę długopisem.", "it": "Scrivo con la penna.", "highlight": "długopisem"},
        {"pl": "Idę z bratem.", "it": "Vado con mio fratello.", "highlight": "z bratem"},
        {"pl": "Jestem lekarzem.", "it": "Sono medico."},
    ],
    "pitfalls": ["Dopo k e g la desinenza è -iem: z Polakiem."],
}
SECOND = LESSON | {"id": "dopelniacz-negazione", "title": "Genitivo della negazione", "level": "A2"}
SECTIONS = [
    {"id": "casi", "title": "I casi", "intro": "Chi fa che cosa a chi.", "lessons": [LESSON, SECOND]}
]


@pytest.fixture
def course(monkeypatch):
    monkeypatch.setattr(content, "load_grammar", lambda *a, **k: copy.deepcopy(SECTIONS))


def broken(**changes):
    return check(LESSON | changes)


def check(lesson):
    return " | ".join(content.check_lesson(lesson))


def test_a_good_lesson_passes_and_typical_mistakes_are_named():
    assert content.check_lesson(LESSON) == []
    assert "keyword ONDA in CAPITALS" in broken(story="EMMA nuota in un'onda.")
    assert "order of the chain" in broken(story="Un'ONDA travolge EMMA.")
    assert "'highlight' must be a piece" in broken(
        examples=[{"pl": "Piszę.", "it": "Scrivo.", "highlight": "długopisem"}] * 3
    )
    assert "must have 3 cells" in broken(
        tables=[{"caption": "x", "headers": ["", "a", "b"], "rows": [["m", "brat"]]}]
    )
    assert "'banner' is" in broken(banner="x" * 40)
    assert "'examples' must hold 3 to 6" in broken(examples=LESSON["examples"][:2])
    assert "'chain' must hold 1 to 4" in broken(chain=[])
    assert "'id' must be a slug" in broken(id="Narzędnik")
    assert "unknown field" in broken(extra="x")
    assert "'level' must be one of" in broken(level="A0")


def test_files_are_checked_and_bad_lessons_are_left_out(tmp_path):
    good = {"id": "casi", "title": "I casi", "intro": "Intro.", "lessons": [LESSON, LESSON | {"story": "niente"}]}
    (tmp_path / "01-casi.json").write_text(json.dumps(good), encoding="utf-8")
    (tmp_path / "02-rotto.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "03-altro.json").write_text(
        json.dumps(good | {"id": "altro", "lessons": [LESSON]}), encoding="utf-8"
    )
    problems = " | ".join(content.check_all(tmp_path, tmp_path / "none"))
    assert "cannot be read as JSON" in problems and "also used in 01-casi.json" in problems
    sections = content.load_grammar(tmp_path)
    assert [(s["id"], len(s["lessons"])) for s in sections] == [("casi", 1)]  # the duplicate id is skipped too
    assert "must be named NN-casi.json" in " ".join(content.check_grammar_file(_named(tmp_path, "casi.json", good)))


def _named(folder, name, data):
    path = folder / "x" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_the_shipped_content_is_valid(monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(content, "POOL_DIR", Path(content.__file__).parent / "data" / "pool")
    assert content.check_all() == []
    assert tuple(cards.PARTS_OF_SPEECH) == content.PARTS_OF_SPEECH
    assert set(content.LEVELS) == set(db.LEVELS)
    lessons = [l for s in content.load_grammar() for l in s["lessons"]]
    if lessons:  # the course ships with the app
        assert len(content.load_grammar()) >= 15 and len(lessons) >= 80
    pool = content.load_pool()
    if pool:
        assert len(pool) >= 500 and len({w["polish"] for w in pool}) == len(pool)


def test_reviews_use_the_same_boxes_as_the_words(conn, course):
    first = grammar.mark_lesson(conn, "narzednik-singolare", "knew", TODAY)
    second = grammar.mark_lesson(conn, "narzednik-singolare", "knew", TODAY)
    assert (first - TODAY).days == 2 and (second - TODAY).days == 4
    assert (grammar.mark_lesson(conn, "narzednik-singolare", "forgot", TODAY) - TODAY).days == 1
    with pytest.raises(LookupError):
        grammar.mark_lesson(conn, "non-esiste", "knew", TODAY)
    lesson = grammar.overview(conn)[0]["lessons"][0]
    assert lesson["last_mark"] == "forgot" and lesson["image_url"] is None and lesson["title"] == LESSON["title"]


def cartoon(**extra):
    return {"svg": GOOD_SVG, "alt": "A backpack surfs.", "soundtrack": SOUNDTRACK} | extra


def test_cartoons_on_the_plan_in_course_order(conn, plan, course, monkeypatch):
    fake = ScriptedAsk(cartoon(), subscription.AnswerError("Claude declined this request."), cartoon())
    monkeypatch.setattr(subscription, "ask", fake)

    result = grammar.draw_lessons(conn, None, plan, TODAY)

    assert result.drawn == ["narzednik-singolare"] and "dopelniacz-negazione" in result.failed
    request = fake.calls[0]
    assert request["system_prompt"] == art.ART_SYSTEM_PROMPT
    assert "rule of Polish GRAMMAR" in request["prompt"]
    assert '1. EMMA  (for the Polish "-em": maschile e neutro)' in request["prompt"]
    assert "z kim? z czym? -em · -ą" in request["prompt"]
    lesson = grammar.overview(conn)[0]["lessons"][0]
    assert lesson["image_url"] == "/media/grammar/narzednik-singolare.svg"
    assert lesson["soundtrack"]["keywords_at"] == [1.8, 3.2]
    assert (plan.data_dir / "images" / "grammar" / "narzednik-singolare.svg").read_text().startswith("<svg")
    jobs = {r["job"] for r in conn.execute("SELECT job FROM usage_log")}
    assert jobs == {"grammar-art"}

    # A second run draws only what is missing; a review made meanwhile is kept.
    grammar.mark_lesson(conn, "dopelniacz-negazione", "shaky", TODAY)
    assert grammar.draw_lessons(conn, None, plan, TODAY).drawn == ["dopelniacz-negazione"]
    assert grammar.overview(conn)[0]["lessons"][1]["last_mark"] == "shaky"
    assert fake.answers == []


def test_limit_section_and_drawing_a_lesson_again(conn, settings, course):
    def client():
        return FakeClient([response([text(json.dumps(cartoon()))], stop_reason="end_turn") for _ in range(2)])

    assert grammar.draw_lessons(conn, client(), settings, TODAY, limit=1).drawn == ["narzednik-singolare"]
    assert grammar.draw_lessons(conn, client(), settings, TODAY, section="altra").drawn == []
    again = grammar.draw_lessons(conn, client(), settings, TODAY, only=["narzednik-singolare", "boh"])
    assert again.drawn == ["narzednik-singolare"] and "boh" in again.failed


def test_page_api_and_lesson_pictures(settings, course):
    conn = db.connect(settings.db_path)
    client_api = FakeClient([response([text(json.dumps(cartoon()))], stop_reason="end_turn")])
    grammar.draw_lessons(conn, client_api, settings, TODAY, limit=1)

    class NoAgent:
        async def run_turn(self, *a, **k):
            raise AssertionError("not expected")

    browser = {"X-Companion": "1"}
    with TestClient(create_app(settings, NoAgent()), headers=browser) as client:
        data = client.get("/api/grammar").json()
        assert data["language"] == "Italian" and [s["id"] for s in data["sections"]] == ["casi"]
        big = SECTIONS[0] | {"lessons": [LESSON | {"id": f"lezione-{n}"} for n in range(40)]}
        content.load_grammar = lambda *a, **k: [copy.deepcopy(big)]  # (the course fixture restores it)
        assert client.get("/api/grammar").headers.get("content-encoding") == "gzip"
        content.load_grammar = lambda *a, **k: copy.deepcopy(SECTIONS)
        first = data["sections"][0]["lessons"][0]
        assert first["chain"][0]["keyword"] == "EMMA" and first["image_url"]
        picture = client.get(first["image_url"])
        assert picture.status_code == 200 and picture.headers["content-type"].startswith("image/svg+xml")
        assert "default-src 'none'" in picture.headers["content-security-policy"]
        for bad in ("../../companion.db", "Narzednik.svg", "x.png", "a" * 80 + ".svg"):
            assert client.get(f"/media/grammar/{bad}").status_code == 404
        assert client.get("/media/other/1.svg").status_code == 404
        marked = client.post("/api/grammar/mark", json={"lesson": "narzednik-singolare", "mark": "knew"})
        assert marked.status_code == 200 and marked.json()["next_review"]
        assert client.post("/api/grammar/mark", json={"lesson": "boh", "mark": "knew"}).status_code == 404
        assert client.post("/api/grammar/mark", json={"lesson": "narzednik-singolare", "mark": "meh"}).status_code == 422
        page = client.get("/").text
        assert 'id="grammar-view" hidden' in page and 'id="tab-grammar"' in page
        assert page.index("/static/words.js") < page.index("/static/grammar.js")
        assert "Slowka" in client.get("/static/grammar.js").text


def test_on_the_api_the_grammar_cartoons_respect_the_budget(conn, settings, course):
    from companion import costs

    costs.record_amount(conn, day=TODAY, job="x", model="m", cost_usd=5)
    with pytest.raises(costs.BudgetExceeded):
        grammar.draw_lessons(conn, FakeClient([]), replace(settings, daily_budget_usd=1.0), TODAY)


def test_limit_counts_cartoons_drawn_and_failing_lessons_cannot_starve_the_rest(conn, plan, monkeypatch):
    lessons = [LESSON | {"id": f"lezione-{n}"} for n in range(1, 7)]
    monkeypatch.setattr(
        content, "load_grammar",
        lambda *a, **k: [{"id": "casi", "title": "I casi", "intro": "x", "lessons": copy.deepcopy(lessons)}],
    )
    declined = subscription.AnswerError("Claude declined this request.")
    fake = ScriptedAsk(declined, cartoon(), declined, declined, cartoon(), cartoon())
    monkeypatch.setattr(subscription, "ask", fake)

    result = grammar.draw_lessons(conn, None, plan, TODAY, limit=2)

    # 2 wanted: lesson 1 fails, 2 is drawn, 3 and 4 fail, and the fourth try is the last one.
    assert result.drawn == ["lezione-2"] and set(result.failed) == {"lezione-1", "lezione-3", "lezione-4"}
    assert len(fake.calls) == 4


def test_the_page_can_ask_for_one_lessons_cartoon(settings, course):
    from companion.polish.jobs import GrammarArtJobs

    class NoAgent:
        async def run_turn(self, *a, **k):
            raise AssertionError("not expected")

    good = FakeClient([response([text(json.dumps(cartoon()))], stop_reason="end_turn")])
    declined = FakeClient([response([text("{}")], stop_reason="refusal")])
    clients = [good, declined]
    jobs = GrammarArtJobs(settings, client_factory=lambda: clients.pop(0))
    with TestClient(create_app(settings, NoAgent(), grammar_jobs=jobs), headers={"X-Companion": "1"}) as client:
        assert client.get("/api/grammar/draw").json()["state"] == "idle"
        assert client.post("/api/grammar/draw", json={"lesson": "boh"}).status_code == 404
        started = client.post("/api/grammar/draw", json={"lesson": "dopelniacz-negazione"})
        assert started.status_code == 202 and started.json()["lesson"] == "dopelniacz-negazione"
        jobs.wait(10)
        assert client.get("/api/grammar/draw").json() == {
            "state": "done", "lesson": "dopelniacz-negazione", "message": "The cartoon is ready.",
        }
        lessons = client.get("/api/grammar").json()["sections"][0]["lessons"]
        assert [bool(l["image_url"]) for l in lessons] == [False, True]
        # A failed drawing is reported, not hidden.
        assert client.post("/api/grammar/draw", json={"lesson": "narzednik-singolare"}).status_code == 202
        jobs.wait(10)
        status = client.get("/api/grammar/draw").json()
        assert status["state"] == "error" and status["lesson"] == "narzednik-singolare"
        assert "declined" in status["message"]

    off = replace(settings, art=False)
    with TestClient(create_app(off, NoAgent()), headers={"X-Companion": "1"}) as client:
        assert client.post("/api/grammar/draw", json={"lesson": "narzednik-singolare"}).status_code == 409
