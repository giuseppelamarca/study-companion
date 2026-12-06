"""Runs the pipeline through the real Anthropic SDK against a local stand-in server.

This checks what the fake client cannot: that the request the SDK actually sends has the
shape we intend, and that the SDK's own response objects can be appended to the history
and sent back on the next turn.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import anthropic
import pytest

from companion import db
from companion.polish import pipeline

from conftest import TODAY, card


def message(content, stop_reason):
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {
            "input_tokens": 900,
            "output_tokens": 400,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        },
    }


def tool_use(tool_id, tool_input):
    return {"type": "tool_use", "id": tool_id, "name": "save_word_card", "input": tool_input}


@pytest.fixture
def api(monkeypatch):
    scripted: list[dict] = []
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"path": self.path, "headers": dict(self.headers), "body": body})
            payload = json.dumps(scripted.pop(0)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("request-id", "req_local")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    client = anthropic.Anthropic(
        api_key="test-key", base_url=f"http://127.0.0.1:{server.server_port}", max_retries=0
    )
    yield client, scripted, seen
    server.shutdown()


def test_two_turn_run_through_the_real_sdk(conn, settings, api):
    client, scripted, seen = api
    db.set_words_per_day(conn, 2)
    db.import_known_words(conn, ["kot"], TODAY)
    scripted += [
        message(
            [
                {"type": "thinking", "thinking": "", "signature": "sig-abc"},
                {"type": "text", "text": "Saving two cards."},
                tool_use("toolu_1", card("kot")),
                tool_use("toolu_2", card("pies")),
            ],
            "tool_use",
        ),
        message([tool_use("toolu_3", card("dom"))], "tool_use"),
    ]

    result = pipeline.run_daily(conn, client, settings, TODAY)

    assert result.saved == ["pies", "dom"]
    assert result.api_calls == 2
    assert result.cost_usd == pytest.approx(2 * (900 * 4 + 400 * 20) / 1_000_000)
    assert conn.execute("SELECT request_id FROM usage_log").fetchone()[0] == "req_local"

    first, second = seen
    assert first["path"].startswith("/v1/messages")
    assert pipeline.FALLBACK_BETA in first["headers"]["anthropic-beta"]
    body = first["body"]
    assert body["fallbacks"] == "default"
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {"effort": "medium"}
    assert body["max_tokens"] == pipeline.MAX_TOKENS
    assert body["tools"][0]["strict"] is True
    assert body["tools"][0]["input_schema"]["additionalProperties"] is False
    assert "tool_choice" not in body and "betas" not in body

    # Turn two carries the assistant turn back unchanged, then both tool results together.
    assistant, results = second["body"]["messages"][1:]
    assert [b["type"] for b in assistant["content"]] == ["thinking", "text", "tool_use", "tool_use"]
    assert assistant["content"][0]["signature"] == "sig-abc"
    assert assistant["content"][2]["input"]["polish"] == "kot"
    assert results["role"] == "user"
    assert [(r["tool_use_id"], r["is_error"]) for r in results["content"]] == [
        ("toolu_1", True),
        ("toolu_2", False),
    ]


def test_refusal_from_the_sdk_response_is_raised(conn, settings, api):
    client, scripted, _ = api
    refusal = message([], "refusal")
    refusal["stop_details"] = {"type": "refusal", "category": None, "explanation": None}
    scripted.append(refusal)

    with pytest.raises(pipeline.PipelineError, match="refusal"):
        pipeline.run_daily(conn, client, settings, TODAY)
