"""The Gemini speech client against a scripted stand-in for Google: no request leaves."""

from __future__ import annotations

import base64
import io
import json
import logging
import urllib.error

import pytest

from companion import db
from companion.voice import gemini

MARKER = "MARKER-KEY-7f3a9c"
SEGMENTS = [{"text": "Ciao! <gasp> Questa è una prova.", "style": "warm"}, {"text": "Fine.", "style": ""}]


def wav(seconds: float = 0.5, rate: int = 24000) -> bytes:
    return gemini.pcm_to_wav(b"\x00\x00" * int(seconds * rate), rate)


def audio_answer(data: bytes | None = None, mime: str = "audio/wav") -> dict:
    data = wav() if data is None else data
    block = {"type": "audio", "data": base64.b64encode(data).decode(), "mime_type": mime}
    return {
        "id": "i1",
        "steps": [
            {"type": "user_input", "content": []},
            {"type": "model_output", "content": [{"type": "text", "text": "x"}, dict(block, data="AAAA"), block]},
        ],
    }


def documented_error(code: str, message: str = "nope") -> dict:
    return {"error": {"code": code, "message": message}}


def classic_error(code: int, status: str, message: str = "nope", reason: str = "", wrap: bool = True):
    error = {"error": {"code": code, "message": message, "status": status,
                       "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}]}}
    return [error] if wrap else error


class FakeResponse:
    def __init__(self, raw: bytes):
        self.raw = raw
        self.status = 200

    def read(self):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeGoogle:
    """Stands in for urllib.request.urlopen: replays (status, body) answers, keeps requests."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests: list[dict] = []

    def __call__(self, request, timeout=None):
        self.requests.append({
            "url": request.full_url,
            "method": request.get_method(),
            "headers": {k.lower(): v for k, v in request.header_items()},
            "body": json.loads(request.data) if request.data else None,
            "timeout": timeout,
        })
        if not self.answers:
            raise AssertionError("more requests than the test scripted")
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        status, payload = answer
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        if status == 200:
            return FakeResponse(raw)
        raise urllib.error.HTTPError(request.full_url, status, "error", {}, io.BytesIO(raw))


def say(fake, **kw):
    kw.setdefault("voice", "Kore")
    kw.setdefault("model", "gemini-3.8-flash-tts")
    kw.setdefault("key", MARKER)
    return gemini.synthesize(SEGMENTS, opener=fake, sleep=lambda s: None, **kw)


def test_a_wav_comes_back_from_the_documented_request():
    fake = FakeGoogle((200, audio_answer(wav(1.25))))
    audio = say(fake)
    assert audio.mime == "audio/wav" and audio.seconds == 1.25 and audio.data[:4] == b"RIFF"
    (req,) = fake.requests
    assert req["url"] == "https://generativelanguage.googleapis.com/v1beta/interactions"
    assert req["method"] == "POST" and req["timeout"] == 120
    assert req["headers"]["x-goog-api-key"] == MARKER
    assert req["headers"]["content-type"] == "application/json"
    assert MARKER not in req["url"] and MARKER not in json.dumps(req["body"])
    assert req["body"] == {
        "model": "gemini-3.8-flash-tts",
        "input": [{"type": "user_input", "content": [
            {"type": "text", "text": "Ciao! <gasp> Questa è una prova.",
             "annotations": [{"type": "speech_metadata", "style": "warm"}]},
            {"type": "text", "text": "Fine."},
        ]}],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": "Kore"}]},
    }
    assert gemini.accepted()["field"] == "speech_config" and gemini.accepted()["field_confirmed"]


def test_no_key_is_voice_off(monkeypatch):
    with pytest.raises(gemini.VoiceOff):
        gemini.synthesize(SEGMENTS, voice="Kore", model="m", opener=FakeGoogle())
    monkeypatch.setenv("GOOGLE_API_KEY", MARKER)
    assert gemini.api_key() == MARKER
    monkeypatch.setenv("GEMINI_API_KEY", "first")
    assert gemini.api_key() == "first"


@pytest.mark.parametrize(
    "answer, error",
    [
        ((401, documented_error("authentication")), gemini.VoiceKeyRejected),
        ((403, documented_error("permission_denied")), gemini.VoiceKeyRejected),
        ((400, classic_error(400, "INVALID_ARGUMENT", "API key not valid. Please pass a valid API key.",
                             "API_KEY_INVALID")), gemini.VoiceKeyRejected),
        ((403, classic_error(403, "PERMISSION_DENIED", wrap=False)), gemini.VoiceKeyRejected),
        ((429, documented_error("quota_exceeded")), gemini.VoiceDailyLimit),
        ((429, classic_error(429, "RESOURCE_EXHAUSTED", "Quota exceeded for metric: requests per day")),
         gemini.VoiceDailyLimit),
        ((400, documented_error("safety")), gemini.VoiceBlocked),
        ((400, documented_error("prohibited_content")), gemini.VoiceBlocked),
        ((404, documented_error("model_not_found")), gemini.VoiceError),
        ((400, documented_error("invalid_request", "bad input")), gemini.VoiceError),
        ((400, b"<html>not json</html>"), gemini.VoiceError),
    ],
)
def test_errors_of_both_shapes_become_one_sentence(answer, error, caplog):
    fake = FakeGoogle(answer)
    with caplog.at_level(logging.WARNING), pytest.raises(error) as raised:
        say(fake)
    assert type(raised.value) is error
    message = str(raised.value)
    assert message.endswith(".") and "{" not in message and MARKER not in message
    assert len(fake.requests) == 1  # none of these is worth a retry
    assert MARKER not in caplog.text


def test_busy_is_retried_with_backoff_then_succeeds():
    pauses = []
    fake = FakeGoogle(
        (429, documented_error("rate_limit_exceeded")),
        (503, classic_error(503, "UNAVAILABLE")),
        (200, audio_answer()),
    )
    audio = gemini.synthesize(SEGMENTS, voice="Kore", model="m", key=MARKER, opener=fake, sleep=pauses.append)
    assert audio.mime == "audio/wav" and len(fake.requests) == 3 and pauses == [2.0, 4.0]


def test_busy_three_times_is_voice_busy_and_unreachable_is_an_error():
    fake = FakeGoogle(*[(429, classic_error(429, "RESOURCE_EXHAUSTED", "Too many requests per minute"))] * 3)
    with pytest.raises(gemini.VoiceBusy):
        say(fake)
    assert len(fake.requests) == 3
    fake = FakeGoogle(*[urllib.error.URLError("no route")] * 3)
    with pytest.raises(gemini.VoiceError, match="could not reach"):
        say(fake)
    assert len(fake.requests) == 3


def test_an_unknown_speech_field_is_retried_once_with_the_other_name_and_remembered():
    unknown = classic_error(400, "INVALID_ARGUMENT",
                            'Invalid JSON payload received. Unknown name "speech_config" at '
                            "'generation_config': Cannot find field.")
    fake = FakeGoogle((400, unknown), (200, audio_answer()))
    say(fake)
    assert [list(r["body"]["generation_config"]) for r in fake.requests] == [
        ["speech_config"], ["structured_speech_config"],
    ]
    assert gemini.accepted()["field"] == "structured_speech_config"
    # The next recording goes straight to the name that worked.
    fake = FakeGoogle((200, audio_answer()))
    say(fake)
    assert list(fake.requests[0]["body"]["generation_config"]) == ["structured_speech_config"]


def test_the_other_field_name_is_tried_only_once():
    fake = FakeGoogle((400, documented_error("parameter_unknown")), (400, documented_error("parameter_unknown")))
    with pytest.raises(gemini.VoiceError):
        say(fake)
    assert len(fake.requests) == 2


def test_mp3_refused_falls_back_to_wav_for_the_life_of_the_process():
    fake = FakeGoogle(
        (400, documented_error("invalid_request", "Unsupported mime_type audio/mp3")),
        (200, audio_answer()),
    )
    audio = say(fake, fmt="mp3")
    assert fake.requests[0]["body"]["response_format"] == {"type": "audio", "mime_type": "audio/mp3"}
    assert fake.requests[1]["body"]["response_format"] == {"type": "audio"}
    assert audio.mime == "audio/wav" and gemini.accepted()["mp3_refused"]
    fake = FakeGoogle((200, audio_answer()))
    say(fake, fmt="mp3")
    assert fake.requests[0]["body"]["response_format"] == {"type": "audio"}


def test_mp3_accepted_and_bad_audio_refused():
    mp3 = b"ID3\x04\x00" + b"\x00" * 100
    audio = say(FakeGoogle((200, audio_answer(mp3, "audio/mp3"))), fmt="mp3")
    assert audio.mime == "audio/mpeg" and audio.extension == "mp3" and audio.seconds is None
    with pytest.raises(gemini.VoiceError, match="no usable audio"):
        say(FakeGoogle((200, audio_answer(b"<html>hello</html>"))))
    with pytest.raises(gemini.VoiceError, match="no usable audio"):
        say(FakeGoogle((200, {"steps": [{"type": "model_output", "content": [{"type": "text", "text": "x"}]}]})))
    with pytest.raises(gemini.VoiceError, match="no usable audio"):
        say(FakeGoogle((200, b"not json")))
    # Raw 16-bit PCM is wrapped as WAV.
    pcm = say(FakeGoogle((200, audio_answer(b"\x00\x00" * 24000, "audio/L16;codec=pcm;rate=24000"))))
    assert pcm.mime == "audio/wav" and pcm.seconds == 1.0


def test_the_key_never_reaches_a_message_or_the_log_even_when_google_echoes_it(caplog):
    echo = documented_error("invalid_request", f"bad request from key {MARKER}")
    with caplog.at_level(logging.DEBUG), pytest.raises(gemini.VoiceError) as raised:
        say(FakeGoogle((400, echo)))
    assert MARKER not in str(raised.value) and MARKER not in caplog.text
    assert "***" in caplog.text


# ---------- the voice ----------


def test_a_prebuilt_voice_is_used_as_it_is(conn):
    fake = FakeGoogle()
    assert gemini.resolve_voice("kore", MARKER, conn=conn, opener=fake) == "Kore"
    assert fake.requests == []


def test_another_name_is_looked_up_and_cached(conn):
    listing = {"voices": [
        {"id": "voices/folarin-x", "display_name": "Folarin", "language_code": "en-NG"},
        {"id": "voices/fola-it-1", "display_name": "Fola", "language_code": "it-IT"},
    ]}
    fake = FakeGoogle((200, listing))
    assert gemini.resolve_voice("Fola", MARKER, conn=conn, opener=fake) == "voices/fola-it-1"
    (req,) = fake.requests
    assert req["method"] == "GET" and req["url"].endswith("/v1beta/voices?search=Fola")
    assert req["headers"]["x-goog-api-key"] == MARKER and MARKER not in req["url"]
    assert json.loads(db.get_setting(conn, gemini.RESOLVED_SETTING)) == {"name": "Fola", "id": "voices/fola-it-1"}
    # Cached: no second lookup.
    assert gemini.resolve_voice("Fola", MARKER, conn=conn, opener=FakeGoogle()) == "voices/fola-it-1"
    assert gemini.cached_voice(conn, "Fola") == "voices/fola-it-1"
    assert gemini.cached_voice(conn, "Other") is None


def test_a_name_not_found_or_a_failed_lookup_uses_the_fallback(conn, caplog):
    with caplog.at_level(logging.WARNING):
        assert gemini.resolve_voice("Fola", MARKER, fallback="puck", conn=conn,
                                    opener=FakeGoogle((200, {"voices": []}))) == "Puck"
        assert gemini.resolve_voice("Fola", MARKER, conn=conn,
                                    opener=FakeGoogle((500, documented_error("api_error")))) == "Puck"
        assert gemini.resolve_voice("Fola", MARKER, conn=conn, opener=FakeGoogle((200, b"[]"))) == "Puck"
    assert "Fola" in caplog.text and MARKER not in caplog.text
    assert db.get_setting(conn, gemini.RESOLVED_SETTING) is None  # nothing cached
    with pytest.raises(gemini.VoiceKeyRejected):
        gemini.resolve_voice("Fola", MARKER, conn=conn, opener=FakeGoogle((403, documented_error("permission_denied"))))


def test_a_connection_cut_mid_answer_is_retried_then_unreachable():
    import http.client

    fake = FakeGoogle(http.client.IncompleteRead(b"half"), (200, audio_answer()))
    assert say(fake).mime == "audio/wav" and len(fake.requests) == 2
    fake = FakeGoogle(*[http.client.IncompleteRead(b"half")] * 3)
    with pytest.raises(gemini.VoiceUnreachable, match="could not reach"):
        say(fake)


def test_details_that_are_not_a_list_are_ignored():
    odd = {"error": {"code": 400, "message": "bad", "status": "INVALID_ARGUMENT", "details": 5}}
    with pytest.raises(gemini.VoiceError, match="refused"):
        say(FakeGoogle((400, odd)))


def test_a_key_with_a_line_break_is_no_key_and_is_never_logged(monkeypatch, caplog):
    monkeypatch.setenv("GEMINI_API_KEY", f"{MARKER}\nSECRETPART")
    with caplog.at_level(logging.DEBUG):
        assert gemini.api_key() == ""
        assert gemini.api_key() == ""
        with pytest.raises(gemini.VoiceOff):
            gemini.synthesize(SEGMENTS, voice="Kore", model="m", opener=FakeGoogle())
    assert MARKER not in caplog.text and "SECRETPART" not in caplog.text
    assert caplog.text.count("line breaks") == 1


def test_a_header_error_never_carries_the_key(caplog):
    def refuse(request, timeout=None):
        raise ValueError(f"Invalid header value {MARKER!r}")

    with caplog.at_level(logging.DEBUG), pytest.raises(gemini.VoiceError) as raised:
        gemini.synthesize(SEGMENTS, voice="Kore", model="m", key=MARKER, opener=refuse, sleep=lambda s: None)
    assert MARKER not in str(raised.value) and MARKER not in caplog.text


def test_the_length_of_an_mp3_is_estimated_from_its_first_frame():
    frame = bytes([0xFF, 0xFB, 0x90, 0x64])  # MPEG-1 layer III, 128 kbit/s, 44.1 kHz
    body = frame + b"\x00" * (16000 * 2 - 4)  # 32,000 bytes at 16,000 bytes a second
    tag = b"ID3\x03\x00\x00" + bytes([0, 0, 0, 20]) + b"\x00" * 20
    assert gemini.mp3_seconds(tag + body) == 2.0
    assert gemini.mp3_seconds(body) == 2.0
    assert gemini.checked_audio(tag + body).seconds == 2.0
    # Nothing recognisable: no guess, and the file is still accepted as an MP3.
    assert gemini.mp3_seconds(b"ID3" + b"\x00" * 40) is None
    assert gemini.mp3_seconds(b"ID3\x03\x00\x00\xff\xff\xff\xff" + b"\x00" * 40) is None
    assert gemini.mp3_seconds(b"") is None


def test_a_daily_limit_is_recognised_whatever_its_code_and_never_retried():
    said = ("Rate limit exceeded for model gemini-3.8-flash-tts (limit: 10 requests per day on Free Tier). "
            "Please retry in 1h28m25s or upgrade your tier at https://ai.dev/rate-limit.")
    fake = FakeGoogle((429, json.dumps({"error": {"code": "too_many_requests", "message": said}}).encode()))
    with pytest.raises(gemini.VoiceDailyLimit) as caught:
        say(fake)
    assert len(fake.requests) == 1 and caught.value.retry_after == 3600 + 28 * 60 + 25
    classic = [{"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Daily quota used.",
                          "details": [{"@type": "x/RetryInfo", "retryDelay": "3600s"}]}}]
    with pytest.raises(gemini.VoiceDailyLimit) as caught:
        say(FakeGoogle((429, json.dumps(classic).encode())))
    assert caught.value.retry_after == 3600
    with pytest.raises(gemini.VoiceDailyLimit) as caught:
        say(FakeGoogle((429, json.dumps({"error": {"code": "quota_exceeded", "message": "x"}}).encode())))
    assert caught.value.retry_after is None
    # A per-minute limit is not the day's: it is retried, then reported as busy.
    minute = json.dumps({"error": {"code": "too_many_requests", "message":
                                   "limit: 3 requests per minute. Please retry in 31.5s."}}).encode()
    fake = FakeGoogle((429, minute), (429, minute), (429, minute))
    with pytest.raises(gemini.VoiceBusy):
        say(fake)
    assert len(fake.requests) == 3
