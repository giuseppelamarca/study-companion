from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from companion import db  # noqa: E402
from companion.config import Settings  # noqa: E402

TODAY = date(2026, 12, 7)


@pytest.fixture(autouse=True)
def no_shipped_pool(tmp_path, monkeypatch):
    """Tests script which words Claude answers with, so the real word pool stays out."""
    from companion.polish import content

    monkeypatch.setattr(content, "POOL_DIR", tmp_path / "no-pool")


@pytest.fixture(autouse=True)
def no_voice_key(monkeypatch):
    """The natural voice is off in every test unless a test sets a key: no test may reach
    Google, and none may see a key from the machine it runs on."""
    from companion.voice import gemini

    for name in gemini.KEY_ENVS:
        monkeypatch.delenv(name, raising=False)
    gemini.reset()
    yield
    gemini.reset()


@pytest.fixture
def conn():
    connection = db.connect(":memory:")
    yield connection
    connection.close()


@pytest.fixture
def settings(tmp_path):
    return Settings(
        data_dir=tmp_path,
        daily_budget_usd=1.0,
        polish_model="claude-opus-5-5",
        polish_effort="medium",
        translation_language="English",
        mnemonic_languages="Italian, English",
        learner_note="",
        fallbacks=True,
        # Most tests script the Messages API; test_subscription.py covers the plan path.
        polish_backend="api",
        study_backend="api",
    )


def card(polish: str, **overrides) -> dict:
    base = {
        "polish": polish,
        "translation": f"{polish}-en",
        "part_of_speech": "noun",
        "example_pl": f"To jest {polish}.",
        "example_translation": f"This is a {polish}-en.",
        "sound_alike": f"{polish}-ish",
        "sound_parts": [{"part": polish, "keyword": f"{polish}-ish"}],
        "sound_alike_language": "Italian",
        "scene": f"A {polish} juggling pierogi.",
        "image_prompt": f"Comic panel: a {polish} juggling pierogi, cheerful.",
    }
    return base | overrides


def tool_use(tool_id: str, tool_input: dict, name: str = "save_word_card"):
    return SimpleNamespace(type="tool_use", id=tool_id, name=name, input=tool_input)


def text(value: str):
    return SimpleNamespace(type="text", text=value)


def response(content, stop_reason="tool_use", model="claude-opus-5-5", inp=1000, out=500):
    return SimpleNamespace(
        content=content,
        stop_reason=stop_reason,
        model=model,
        usage=SimpleNamespace(
            input_tokens=inp,
            output_tokens=out,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        ),
        _request_id="req_test",
    )


class FakeClient:
    """Stands in for anthropic.Anthropic: replays scripted responses, records requests."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests: list[dict] = []
        endpoint = SimpleNamespace(create=self._create)
        self.messages = endpoint
        self.beta = SimpleNamespace(messages=endpoint)

    def _create(self, **kwargs):
        # Snapshot the message list: the pipeline keeps appending to the same list.
        self.requests.append(kwargs | {"messages": list(kwargs["messages"])})
        if not self._responses:
            raise AssertionError("pipeline made more API calls than the test scripted")
        return self._responses.pop(0)
