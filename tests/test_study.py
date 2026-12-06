"""Study sessions through the web API, with a scripted agent in place of the Agent SDK."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from companion import costs, db
from companion.study.agent import AgentError, TurnResult
from companion.study.prompts import MAX_SOURCE_CHARS
from companion.web import create_app

BROWSER = {"X-Companion": "1"}  # what the page and the extension send
PAGE = {"title": "Photosynthesis", "url": "https://example.org/photo", "text": "Plants make sugar."}


class FakeAgent:
    """Answers at once, or waits for `release` when `hold` is set."""

    def __init__(self):
        self.calls: list[dict] = []
        self.fail_with: str | None = None
        self.hold: asyncio.Event | None = None
        self.total_cost = 0.0

    async def run_turn(self, prompt, *, workdir, resume, model="m", effort="e"):
        self.calls.append(
            {"prompt": prompt, "workdir": workdir, "resume": resume, "model": model, "effort": effort}
        )
        if self.hold is not None:
            await self.hold.wait()
        if self.fail_with:
            raise AgentError(self.fail_with)
        self.total_cost += 0.02  # cumulative, like the SDK reports it
        return TurnResult(
            text=f"answer {len(self.calls)}",
            sdk_session_id="sdk-123",
            session_cost_usd=self.total_cost,
            model="claude-opus-5-5",
            usage={"input_tokens": 100, "output_tokens": 20},
        )


@pytest.fixture
def agent():
    return FakeAgent()


@pytest.fixture
def client(settings, agent):
    with TestClient(create_app(settings, agent), headers=BROWSER) as test_client:
        yield test_client


def wait_ready(client, session_id):
    for _ in range(200):
        session = client.get(f"/api/study/sessions/{session_id}").json()
        if session["status"] != "working":
            return session
    raise AssertionError("session never left 'working'")


def test_overview_then_deeper_then_question(client, agent, settings):
    created = client.post("/api/study/sessions", json=PAGE)
    assert created.status_code == 202
    session_id = created.json()["id"]
    session = wait_ready(client, session_id)

    assert session["status"] == "ready"
    assert [(m["role"], m["kind"], m["content"]) for m in session["messages"]] == [
        ("assistant", "overview", "answer 1")
    ]
    first = agent.calls[0]
    assert first["resume"] is None
    assert "<page>\nPlants make sugar.\n</page>" in first["prompt"]
    assert "Title: Photosynthesis" in first["prompt"]
    assert (settings.study_dir / session_id / "source.txt").read_text() == "Plants make sugar."

    assert client.post(
        f"/api/study/sessions/{session_id}/turns", json={"kind": "deeper"}
    ).status_code == 202
    session = wait_ready(client, session_id)
    assert session["depth"] == 1
    # Every later turn resumes the same Agent SDK session and does not resend the page.
    assert agent.calls[1]["resume"] == "sdk-123"
    assert "level 1" in agent.calls[1]["prompt"] and "Plants make sugar" not in agent.calls[1]["prompt"]

    client.post(
        f"/api/study/sessions/{session_id}/turns",
        json={"kind": "question", "text": "Why sugar?", "quote": "Plants make sugar."},
    )
    session = wait_ready(client, session_id)
    assert "<passage>\nPlants make sugar.\n</passage>" in agent.calls[2]["prompt"]
    assert [m["kind"] for m in session["messages"]] == [
        "overview", "deeper", "deeper", "question", "question",
    ]
    assert session["messages"][3]["content"] == "> Plants make sugar.\n\nWhy sugar?"

    listed = client.get("/api/study/sessions").json()
    assert [s["id"] for s in listed] == [session_id] and "messages" not in listed[0]


def test_each_turn_is_logged_at_its_own_cost_not_the_running_total(client, agent, settings):
    session_id = client.post("/api/study/sessions", json=PAGE).json()["id"]
    wait_ready(client, session_id)
    client.post(f"/api/study/sessions/{session_id}/turns", json={"kind": "deeper"})
    wait_ready(client, session_id)

    conn = db.connect(settings.db_path)
    rows = conn.execute("SELECT job, cost_usd FROM usage_log ORDER BY id").fetchall()
    assert [(r["job"], round(r["cost_usd"], 4)) for r in rows] == [("study", 0.02), ("study", 0.02)]
    assert client.get("/api/health").json()["spent_today_usd"] == 0.04


def test_agent_failure_is_shown_and_the_session_can_be_retried(client, agent):
    agent.fail_with = "The API key was rejected."
    session_id = client.post("/api/study/sessions", json=PAGE).json()["id"]
    session = wait_ready(client, session_id)
    assert (session["status"], session["error"]) == ("error", "The API key was rejected.")

    agent.fail_with = None
    client.post(f"/api/study/sessions/{session_id}/turns", json={"kind": "question", "text": "Hi?"})
    session = wait_ready(client, session_id)
    assert (session["status"], session["error"]) == ("ready", None)


def test_busy_session_rejects_a_second_turn_and_delete(client, agent):
    session_id = client.post("/api/study/sessions", json=PAGE).json()["id"]
    wait_ready(client, session_id)
    agent.hold = asyncio.Event()

    assert client.post(
        f"/api/study/sessions/{session_id}/turns", json={"kind": "deeper"}
    ).status_code == 202
    again = client.post(f"/api/study/sessions/{session_id}/turns", json={"kind": "deeper"})
    assert again.status_code == 409
    assert client.delete(f"/api/study/sessions/{session_id}").status_code == 409

    client.portal.call(agent.hold.set)
    assert wait_ready(client, session_id)["status"] == "ready"
    assert client.delete(f"/api/study/sessions/{session_id}").status_code == 204
    assert client.get(f"/api/study/sessions/{session_id}").status_code == 404


def test_input_checks(client, agent):
    assert client.post("/api/study/sessions", json=PAGE | {"text": "   "}).status_code == 422
    too_long = client.post("/api/study/sessions", json=PAGE | {"text": "x" * (MAX_SOURCE_CHARS + 1)})
    assert too_long.status_code == 413 and "Select the part" in too_long.json()["detail"]
    assert client.get("/api/study/sessions/nope").status_code == 404
    assert client.post("/api/study/sessions/nope/turns", json={"kind": "deeper"}).status_code == 404

    session_id = client.post("/api/study/sessions", json=PAGE).json()["id"]
    wait_ready(client, session_id)
    empty = client.post(f"/api/study/sessions/{session_id}/turns", json={"kind": "question"})
    assert empty.status_code == 422
    assert client.post(
        f"/api/study/sessions/{session_id}/turns", json={"kind": "sing"}
    ).status_code == 422
    assert len(agent.calls) == 1


def test_budget_cap_blocks_new_work(client, agent, settings):
    conn = db.connect(settings.db_path)
    costs.record_amount(conn, day=__import__("datetime").date.today(), job="x", model="m", cost_usd=5)
    response = client.post("/api/study/sessions", json=PAGE)
    assert response.status_code == 429 and "Daily budget reached" in response.json()["detail"]
    assert agent.calls == []


def test_on_the_plan_the_money_cap_does_not_apply(settings, agent):
    conn = db.connect(settings.db_path)
    costs.record_amount(conn, day=__import__("datetime").date.today(), job="x", model="m", cost_usd=5)
    on_plan = replace(settings, study_backend="subscription")
    with TestClient(create_app(on_plan, agent), headers=BROWSER) as client:
        response = client.post("/api/study/sessions", json=PAGE)
        assert response.status_code == 202
        wait_ready(client, response.json()["id"])
    assert len(agent.calls) == 1


def test_access_token(settings, agent):
    guarded = replace(settings, access_token="s3cret")
    with TestClient(create_app(guarded, agent), headers=BROWSER) as client:
        assert client.get("/api/health").status_code == 401
        assert client.get("/api/health", headers={"Authorization": "Bearer nope"}).status_code == 401
        assert client.get("/api/health", headers={"Authorization": "Bearer s3cret"}).status_code == 200


def test_refuses_to_listen_on_the_network_without_a_token(settings, agent):
    with pytest.raises(ValueError, match="COMPANION_ACCESS_TOKEN"):
        create_app(replace(settings, host="0.0.0.0"), agent)
    create_app(replace(settings, host="0.0.0.0", access_token="t"), agent)
    create_app(replace(settings, host="::1"), agent)


def test_turns_cut_off_by_a_restart_are_marked_failed(settings, agent):
    agent.hold = asyncio.Event()
    conn = db.connect(settings.db_path)
    from companion.study import store

    session_id = store.create_session(conn, "T", "u", 3)  # left 'working' by a crash
    with TestClient(create_app(settings, agent), headers=BROWSER) as client:
        session = client.get(f"/api/study/sessions/{session_id}").json()
        assert session["status"] == "error" and "restarted" in session["error"]


def test_changes_without_the_custom_header_are_refused_even_without_a_token(settings, agent):
    # Another web site could make the browser POST here; it cannot add this header.
    with TestClient(create_app(settings, agent)) as client:
        refused = client.post("/api/study/sessions", json=PAGE)
        assert refused.status_code == 403 and agent.calls == []
        assert client.get("/api/study/sessions").status_code == 200


@pytest.mark.parametrize(
    "host, bind, open_lan, allowed",
    [
        ("127.0.0.1", "", False, True),
        ("0.0.0.0", "127.0.0.1", False, True),  # Docker, published on the mini PC only
        ("0.0.0.0", "192.168.68.134", False, False),  # home network needs a token...
        ("0.0.0.0", "192.168.68.134", True, True),  # ...unless the owner opts out
        ("0.0.0.0", "100.101.102.103", True, True),  # Tailscale
        ("0.0.0.0", "8.8.8.8", True, False),  # never on a public address
        ("0.0.0.0", "", True, False),  # all interfaces, unknown exposure
        ("192.168.1.20", "", True, True),  # systemd on a home address
    ],
)
def test_who_may_skip_the_token(settings, agent, host, bind, open_lan, allowed):
    configured = replace(settings, host=host, bind=bind, open_on_home_network=open_lan)
    if allowed:
        create_app(configured, agent)
    else:
        with pytest.raises(ValueError, match="COMPANION_ACCESS_TOKEN"):
            create_app(configured, agent)


def test_open_home_network_needs_no_sign_in(settings, agent):
    configured = replace(settings, host="0.0.0.0", bind="192.168.68.134", open_on_home_network=True)
    with TestClient(create_app(configured, agent), headers=BROWSER, follow_redirects=False) as client:
        assert client.get("/").status_code == 200
        assert client.get("/login").headers["location"] == "/"
        assert client.get("/api/health").json()["token_required"] is False


def test_add_the_next_screen_to_a_session(client, agent, settings):
    session_id = client.post("/api/study/sessions", json=PAGE).json()["id"]
    wait_ready(client, session_id)

    added = client.post(
        f"/api/study/sessions/{session_id}/turns",
        json={"kind": "add", "text": "Screen two: chlorophyll absorbs red and blue light.", "quote": "Screen two"},
    )
    assert added.status_code == 202
    session = wait_ready(client, session_id)
    assert session["messages"][-2]["content"] == "Added: Screen two (51 characters)"
    assert session["messages"][-1]["kind"] == "add"
    prompt = agent.calls[-1]
    assert prompt["resume"] == "sdk-123"
    assert "next part of the same material" in prompt["prompt"]
    assert "<page>\nScreen two: chlorophyll absorbs red and blue light.\n</page>" in prompt["prompt"]
    source = (settings.study_dir / session_id / "source.txt").read_text()
    assert source.startswith("Plants make sugar.") and "----- Screen two -----" in source

    empty = client.post(f"/api/study/sessions/{session_id}/turns", json={"kind": "add", "text": "  "})
    assert empty.status_code == 422
    too_long = client.post(
        f"/api/study/sessions/{session_id}/turns", json={"kind": "question", "text": "x" * 4001}
    )
    assert too_long.status_code == 422


class MapAgent(FakeAgent):
    """Answers mind map requests with a JSON tree, everything else as usual."""

    def __init__(self, map_text):
        super().__init__()
        self.map_text = map_text

    async def run_turn(self, prompt, *, workdir, resume, **choice):
        result = await super().run_turn(prompt, workdir=workdir, resume=resume, **choice)
        if "mind map" in prompt:
            result.text = self.map_text
        return result


@pytest.fixture
def map_client(settings):
    text = '```json\n{"central": "Photosynthesis", "branches": [{"label": "Light", "children": [{"label": "Chlorophyll"}]}]}\n```'
    agent = MapAgent(text)
    with TestClient(create_app(settings, agent), headers=BROWSER) as test_client:
        yield test_client, agent


def test_mind_map_turn_is_stored_as_clean_json_and_can_be_updated(map_client):
    client, agent = map_client
    session_id = client.post("/api/study/sessions", json=PAGE).json()["id"]
    wait_ready(client, session_id)

    client.post(f"/api/study/sessions/{session_id}/turns", json={"kind": "mindmap"})
    session = wait_ready(client, session_id)
    assert session["status"] == "ready"
    shown, answer = session["messages"][-2:]
    assert (shown["role"], shown["kind"], shown["content"]) == ("user", "mindmap", "Mind map")
    assert answer["kind"] == "mindmap"
    assert json.loads(answer["content"]) == {
        "central": "Photosynthesis",
        "branches": [{"label": "Light", "children": [{"label": "Chlorophyll"}]}],
    }
    assert "Turn everything" in agent.calls[-1]["prompt"] and agent.calls[-1]["resume"] == "sdk-123"

    client.post(f"/api/study/sessions/{session_id}/turns", json={"kind": "mindmap"})
    session = wait_ready(client, session_id)
    assert session["messages"][-2]["content"] == "Update the mind map"
    assert "Update the mind map" in agent.calls[-1]["prompt"]


def test_unusable_mind_map_becomes_a_retryable_error(settings):
    agent = MapAgent("I'd rather describe it in words.")
    with TestClient(create_app(settings, agent), headers=BROWSER) as client:
        session_id = client.post("/api/study/sessions", json=PAGE).json()["id"]
        wait_ready(client, session_id)
        client.post(f"/api/study/sessions/{session_id}/turns", json={"kind": "mindmap"})
        session = wait_ready(client, session_id)
        assert session["status"] == "error" and "mind map" in session["error"]
        assert session["messages"][-1]["role"] == "user"  # no broken map stored


def test_model_and_effort_are_chosen_on_the_server_and_shown_per_answer(client, agent, settings):
    choice = client.get("/api/study/settings").json()
    assert (choice["model"], choice["effort"]) == (settings.study_model, settings.study_effort)
    assert [m["id"] for m in choice["models"]][0] == "claude-fable-5-2"

    saved = client.put("/api/study/settings", json={"model": "claude-fable-5-2", "effort": "xhigh"}).json()
    assert (saved["model"], saved["effort"]) == ("claude-fable-5-2", "xhigh")
    assert client.put("/api/study/settings", json={"model": "gpt-9"}).status_code == 422
    assert client.put("/api/study/settings", json={"effort": "turbo"}).status_code == 422

    session_id = client.post("/api/study/sessions", json=PAGE).json()["id"]
    session = wait_ready(client, session_id)
    assert (agent.calls[-1]["model"], agent.calls[-1]["effort"]) == ("claude-fable-5-2", "xhigh")
    answer = session["messages"][-1]
    assert answer["effort"] == "xhigh" and answer["model"]  # the model the SDK reported

    client.put("/api/study/settings", json={"effort": "high"})  # change mid-session
    client.post(f"/api/study/sessions/{session_id}/turns", json={"kind": "deeper"})
    wait_ready(client, session_id)
    assert (agent.calls[-1]["model"], agent.calls[-1]["effort"]) == ("claude-fable-5-2", "high")
