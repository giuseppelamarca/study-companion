"""The study agent through the real Agent SDK and its bundled Claude Code program.

Only the API itself is replaced, by a local server that streams canned replies. This checks
what a fake agent cannot: the options really give a tool-less agent, a later turn really
resumes the saved conversation from a new process, and failures become readable errors.
"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from companion.study.agent import AgentError, SdkStudyAgent
from companion.study.prompts import MAX_SOURCE_CHARS, SYSTEM_PROMPT, overview_prompt

claude_agent_sdk = pytest.importorskip("claude_agent_sdk")


def sse(model: str, text: str) -> bytes:
    usage = {"input_tokens": 1000, "output_tokens": 1, "cache_creation_input_tokens": 0,
             "cache_read_input_tokens": 0}
    events = [
        {"type": "message_start", "message": {
            "id": "msg_test", "type": "message", "role": "assistant", "model": model,
            "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
         "usage": {"output_tokens": 50}},
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


@pytest.fixture
def api(monkeypatch):
    seen: list[dict] = []
    state = {"status": 200}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send(self, code: int, content_type: str, payload: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self._send(200, "application/json", b'{"data": [], "has_more": false}')

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if "/v1/messages" not in self.path or "count_tokens" in self.path:
                return self._send(200, "application/json", b'{"input_tokens": 1}')
            seen.append(body | {"_auth": {
                "x-api-key": self.headers.get("x-api-key"),
                "authorization": self.headers.get("authorization"),
            }})
            if state["status"] != 200:
                error = {"type": "error", "error": {"type": "authentication_error",
                                                    "message": "invalid x-api-key"}}
                return self._send(state["status"], "application/json", json.dumps(error).encode())
            self._send(200, "text/event-stream", sse(body["model"], f"Reply number {len(seen)}."))

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    # Make sure the subprocess uses the test key, not a login from the surrounding machine.
    for name in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    yield seen, state
    server.shutdown()


def request_text(body: dict) -> str:
    return json.dumps(body["messages"])


def test_tool_less_agent_resumes_its_session_from_a_new_process(settings, api):
    seen, _ = api
    agent = SdkStudyAgent(settings)
    workdir = settings.study_dir / "s1"

    page = "FIRST-PAGE-MARKER " + "lorem ipsum " * 20_000  # about 240k characters
    assert len(page) < MAX_SOURCE_CHARS
    first = asyncio.run(
        agent.run_turn(
            overview_prompt("T", "https://example.org", page, ""),
            workdir=workdir, resume=None, model="claude-fable-5-2", effort="xhigh",
        )
    )
    second = asyncio.run(
        agent.run_turn(
            "More detail, please.", workdir=workdir, resume=first.sdk_session_id,
            model="claude-opus-5-5", effort="medium",
        )
    )

    assert first.text == "Reply number 1." and second.text == "Reply number 2."
    assert second.sdk_session_id == first.sdk_session_id
    assert first.model == "claude-fable-5-2"
    # 1000 input + 50 output tokens per turn: $0.010 on Fable 5.2, $0.005 on Opus 5.5.
    # The second total includes the first turn.
    assert first.session_cost_usd == pytest.approx(0.010)
    assert second.session_cost_usd == pytest.approx(0.015)

    # The choice is applied per turn, even inside one resumed session.
    assert (seen[0]["model"], seen[0]["output_config"]["effort"]) == ("claude-fable-5-2", "xhigh")
    assert (seen[1]["model"], seen[1]["output_config"]["effort"]) == ("claude-opus-5-5", "medium")
    for body in seen:
        assert body["tools"] == []
        assert SYSTEM_PROMPT.splitlines()[0] in json.dumps(body["system"])
    # The whole long page went through, and the second request carries the first exchange.
    assert request_text(seen[0]).count("lorem ipsum") == 20_000
    assert "FIRST-PAGE-MARKER" in request_text(seen[1])
    assert "Reply number 1." in request_text(seen[1])
    assert "More detail, please." in request_text(seen[1])

    transcripts = list(settings.claude_config_dir.glob("projects/*/*.jsonl"))
    assert [t.stem for t in transcripts] == [first.sdk_session_id]


def test_rejected_api_key_becomes_a_readable_error(settings, api):
    seen, state = api
    state["status"] = 401
    with pytest.raises(AgentError, match="API key was rejected"):
        asyncio.run(
            SdkStudyAgent(settings).run_turn(
                "Hi", workdir=settings.study_dir / "s2", resume=None, model="claude-opus-5-5", effort="low"
            )
        )
    assert len(seen) >= 1



def plan_agent(settings):
    from dataclasses import replace

    return SdkStudyAgent(replace(settings, study_backend="subscription"))


def test_plan_mode_signs_in_with_the_plan_token_and_hides_the_api_key(settings, api, monkeypatch):
    seen, _ = api
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-test-plan-token")
    # ANTHROPIC_API_KEY=test-key is still in the environment (see the api fixture).
    result = asyncio.run(
        plan_agent(settings).run_turn(
            "Hi", workdir=settings.study_dir / "p1", resume=None, model="claude-fable-5-2", effort="xhigh"
        )
    )
    assert result.plan is True and result.text == "Reply number 1."
    auth = seen[0]["_auth"]
    assert auth["x-api-key"] is None
    assert auth["authorization"] == "Bearer sk-ant-oat01-test-plan-token"


def test_plan_mode_needs_the_token(settings, api, monkeypatch):
    seen, _ = api
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    with pytest.raises(AgentError, match="CLAUDE_CODE_OAUTH_TOKEN"):
        asyncio.run(
            plan_agent(settings).run_turn(
                "Hi", workdir=settings.study_dir / "p2", resume=None, model="claude-opus-5-5", effort="low"
            )
        )
    assert seen == []


def test_plan_mode_rejected_token_says_how_to_fix_it(settings, api, monkeypatch):
    seen, state = api
    state["status"] = 401
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-expired")
    with pytest.raises(AgentError, match="claude setup-token"):
        asyncio.run(
            plan_agent(settings).run_turn(
                "Hi", workdir=settings.study_dir / "p3", resume=None, model="claude-opus-5-5", effort="low"
            )
        )
