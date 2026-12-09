"""Google's Gemini speech API (Gemini 3.8 Flash TTS), with the standard library only.

One request turns a voice script (segments with a delivery style each) into one audio
file. The key is read from GEMINI_API_KEY (or GOOGLE_API_KEY) when a request is made, sent
only in the x-goog-api-key header, and never written anywhere: not in a log line, not in
an error message, not in the database.

Two things about the API are learned from the server's answers and remembered for the life
of the process (checked with a real key in December 2026: the guide's field and MP3 both
work, but the client still adapts if that changes):
- the speech settings field: `speech_config` (the guide) or `structured_speech_config`
  (the API reference). A 400 that names an unknown parameter is retried once with the
  other name;
- MP3 (VOICE_FORMAT=mp3, used only for a story recorded without the keywords: the
  keywords are cut from WAV): if the server refuses it, WAV from then on.

Errors come in two shapes, both handled: the documented
`{"error": {"code": "quota_exceeded", "message": ...}}` and the classic Google one
`{"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", ...}}`, sometimes in a JSON array.
"""

from __future__ import annotations

import base64
import http.client
import io
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from dataclasses import dataclass
from typing import Any, Callable

log = logging.getLogger(__name__)

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
KEY_ENVS = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
TIMEOUT = 120
TRIES = 3  # for a busy server: the first try and two more, after 2 s and 4 s
SPEECH_FIELDS = ("speech_config", "structured_speech_config")
RESOLVED_SETTING = "voice.resolved"

# The 30 prebuilt voices. Any other name is looked up in the Extended Voice Library.
PREBUILT = (
    "Zephyr", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Aoede", "Callirrhoe",
    "Autonoe", "Enceladus", "Iapetus", "Umbriel", "Algieba", "Despina", "Erinome", "Algenib",
    "Rasalgethi", "Laomedeia", "Achernar", "Alnilam", "Schedar", "Gacrux", "Pulcherrima",
    "Achird", "Zubenelgenubi", "Vindemiatrix", "Sadachbia", "Sadaltager", "Sulafat",
)

Opener = Callable[..., Any]


# ---------- errors: one sentence for the page, never the key or the provider's body ----------


class VoiceError(RuntimeError):
    """The recording failed. The message is one sentence the page can show."""


class VoiceOff(VoiceError):
    """No key: the natural voice is not set up."""


class VoiceKeyRejected(VoiceError):
    pass


class VoiceDailyLimit(VoiceError):
    """The day's quota is used. `retry_after`: the seconds Google said to wait, if it did."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class VoiceBusy(VoiceError):
    pass


class VoiceBlocked(VoiceError):
    pass


class VoiceUnreachable(VoiceError):
    """No answer at all, after the retries."""


NO_KEY = "The natural voice is not set up (no GEMINI_API_KEY on the mini PC)."
KEY_REJECTED = "Google refused the voice key. Check GEMINI_API_KEY on the mini PC."
DAILY_LIMIT = "Google's daily limit for the voice is reached."
BUSY = "Google's voice is busy right now. Try again in a minute."
BLOCKED = "Google would not read this story aloud."
UNREACHABLE = "The mini PC could not reach Google's voice service."
REFUSED = "Google refused the voice request."
BAD_AUDIO = "Google's answer held no usable audio."

BLOCKED_CODES = {
    "safety", "recitation", "language", "prohibited_content", "spii", "blocklist", "content_blocked",
}
BUSY_CODES = {"rate_limit_exceeded", "too_many_requests", "api_error", "service_unavailable",
              "deadline_exceeded", "internal", "unavailable"}


def api_key() -> str:
    """The key from the environment, read at call time. Empty when there is none."""
    for name in KEY_ENVS:
        value = os.environ.get(name, "").strip()
        if value:
            if any(c.isspace() or not c.isprintable() for c in value):
                # A badly quoted .env line. Such a key would end up in a header error, and
                # so in the log: it counts as no key, and that is said once, without it.
                _warn_bad_key(name)
                return ""
            return value
    return ""


_bad_key_said: set[str] = set()


def _warn_bad_key(name: str) -> None:
    if name not in _bad_key_said:
        _bad_key_said.add(name)
        log.warning("%s holds spaces or line breaks; the natural voice is off until it is fixed.", name)


@dataclass
class Audio:
    data: bytes
    mime: str  # "audio/wav" or "audio/mpeg"
    seconds: float | None

    @property
    def extension(self) -> str:
        return "mp3" if self.mime == "audio/mpeg" else "wav"


# ---------- what the server accepted, remembered for the life of the process ----------


class _Learned:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.speech_field = SPEECH_FIELDS[0]
        self.field_confirmed = False
        self.mp3_refused = False
        self.last_format: str | None = None


learned = _Learned()


def accepted() -> dict[str, Any]:
    """What the server took so far: the speech field and the audio format (for `voice check`)."""
    with learned.lock:
        return {
            "field": learned.speech_field,
            "field_confirmed": learned.field_confirmed,
            "format": learned.last_format,
            "mp3_refused": learned.mp3_refused,
        }


def reset() -> None:
    """Forget what was learned (tests)."""
    learned.reset()
    _bad_key_said.clear()


# ---------- reading the server's answer ----------


@dataclass
class _Failure:
    status: int  # HTTP status
    code: str  # the error code, lower case ("quota_exceeded", "resource_exhausted", "400"...)
    message: str  # the provider's message: for the log (key removed), never for the page
    raw: str


def _error_of(status: int, body: bytes, key: str) -> _Failure:
    text = body.decode("utf-8", "replace")
    if key:
        text = text.replace(key, "***")
    try:
        data: Any = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, list) and data:
        data = data[0]
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return _Failure(status, str(status), "", text)
    code = error.get("code")
    named = error.get("status")
    # Documented shape: code is a word. Classic shape: code is the number, status the word.
    word = code if isinstance(code, str) else named if isinstance(named, str) else str(status)
    details = error.get("details")
    reasons = " ".join(
        str(d.get("reason", "")) for d in (details if isinstance(details, list) else []) if isinstance(d, dict)
    )
    message = str(error.get("message", ""))
    return _Failure(status, word.lower(), f"{message} {reasons}".strip(), text)


def _log_failure(what: str, failure: _Failure) -> None:
    log.warning("Gemini %s failed: HTTP %s %s: %s", what, failure.status, failure.code, failure.message[:300])


def _is_daily(failure: _Failure) -> bool:
    """The day's quota, whatever the code. Seen with a free key in December 2026: HTTP 429
    `too_many_requests`, "limit: 10 requests per day on Free Tier. Please retry in 1h28m25s".
    Trying again a moment later cannot work, and every try would count as a request."""
    if failure.code == "quota_exceeded":
        return True
    if failure.status == 429 or failure.code in ("resource_exhausted", "too_many_requests", "rate_limit_exceeded"):
        return bool(re.search(r"per ?day|daily", failure.raw, re.IGNORECASE))
    return False


def _retry_after(failure: _Failure) -> float | None:
    """The wait Google names ("retry in 1h28m25s", or a retryDelay of "3600s"), in seconds."""
    said = re.search(r"retry in\s+((?:\d+h)?(?:\d+m(?!s))?(?:\d+(?:\.\d+)?s)?)", failure.raw, re.IGNORECASE)
    if said and said.group(1):
        parts = re.findall(r"(\d+(?:\.\d+)?)([hms])", said.group(1))
        return sum(float(n) * {"h": 3600, "m": 60, "s": 1}[unit] for n, unit in parts) or None
    delay = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', failure.raw)
    return float(delay.group(1)) if delay else None


def _unknown_parameter(failure: _Failure) -> bool:
    if failure.status != 400:
        return False
    if failure.code == "parameter_unknown":
        return True
    return bool(
        re.search(r"unknown (name|field|parameter)|unrecognized|cannot find field|no such field",
                  failure.message, re.IGNORECASE)
        and "speech_config" in failure.message
    )


def _format_refused(failure: _Failure) -> bool:
    return failure.status == 400 and bool(
        re.search(r"mime|mp3|mpeg|format", failure.message, re.IGNORECASE)
    ) and "speech_config" not in failure.message


def _raise_for(failure: _Failure) -> None:
    """Turn a final failure into the exception for the page."""
    code, status = failure.code, failure.status
    if code in BLOCKED_CODES:
        raise VoiceBlocked(BLOCKED)
    if _is_daily(failure):
        raise VoiceDailyLimit(DAILY_LIMIT, _retry_after(failure))
    if (
        status == 401
        or code in ("authentication", "unauthenticated", "permission_denied")
        or status == 403
        or "API_KEY_INVALID" in failure.message
    ):
        raise VoiceKeyRejected(KEY_REJECTED)
    if _retryable(failure):
        raise VoiceBusy(BUSY)
    if status == 404 or code in ("model_not_found", "not_found"):
        raise VoiceError("Google does not know this voice model. Check VOICE_MODEL.")
    raise VoiceError(REFUSED)


def _retryable(failure: _Failure) -> bool:
    if _is_daily(failure):
        return False
    return failure.status in (408, 429) or failure.status >= 500 or failure.code in BUSY_CODES


# ---------- the HTTP calls ----------


def _send(request: urllib.request.Request, opener: Opener) -> tuple[int, bytes]:
    """(status, body). HTTP errors come back as their status; no answer at all is (0, b"")."""
    try:
        with opener(request, timeout=TIMEOUT) as response:
            return getattr(response, "status", 200) or 200, response.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read() or b""
        except Exception:  # noqa: BLE001 - the status alone is enough
            body = b""
        return exc.code, body
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError) as exc:
        # A connection cut mid-answer (IncompleteRead) counts as no answer. Only the type is
        # logged: a ValueError from a bad header would quote the header, that is the key.
        log.warning("Gemini unreachable: %s", type(exc).__name__)
        return 0, b""


def _request(url: str, key: str, body: dict[str, Any] | None = None) -> urllib.request.Request:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET")
    request.add_header("x-goog-api-key", key)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    return request


def build_body(
    segments: list[dict[str, str]], *, voice: str, model: str, mime: str | None, field: str
) -> dict[str, Any]:
    content = []
    for segment in segments:
        item: dict[str, Any] = {"type": "text", "text": segment["text"]}
        if segment.get("style"):
            item["annotations"] = [{"type": "speech_metadata", "style": segment["style"]}]
        content.append(item)
    response_format: dict[str, Any] = {"type": "audio"}
    if mime:
        response_format["mime_type"] = mime
    return {
        "model": model,
        "input": [{"type": "user_input", "content": content}],
        "response_format": response_format,
        "generation_config": {field: [{"voice": voice}]},
    }


def synthesize(
    segments: list[dict[str, str]],
    *,
    voice: str,
    model: str,
    fmt: str = "wav",
    key: str | None = None,
    opener: Opener | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Audio:
    """Record the script. Raises VoiceOff, VoiceKeyRejected, VoiceDailyLimit, VoiceBusy,
    VoiceBlocked or VoiceError."""
    key = key if key is not None else api_key()
    if not key:
        raise VoiceOff(NO_KEY)
    opener = opener or urllib.request.urlopen
    sleep = sleep or time.sleep
    url = f"{BASE_URL}/interactions"
    switched_field = False
    tries = 0
    while True:
        with learned.lock:
            field = learned.speech_field
            want_mp3 = fmt == "mp3" and not learned.mp3_refused
        body = build_body(segments, voice=voice, model=model, mime="audio/mp3" if want_mp3 else None, field=field)
        status, raw = _send(_request(url, key, body), opener)
        if status == 200:
            audio = _audio_of(raw)
            with learned.lock:
                if learned.speech_field == field:
                    learned.field_confirmed = True
                learned.last_format = audio.mime
            return audio
        if status == 0:
            failure = _Failure(0, "unreachable", "", "")
        else:
            failure = _error_of(status, raw, key)
            _log_failure("speech", failure)
        if _unknown_parameter(failure) and not switched_field:
            switched_field = True
            with learned.lock:
                if learned.speech_field == field:
                    learned.speech_field = SPEECH_FIELDS[1 - SPEECH_FIELDS.index(field)]
            log.warning("Gemini refused %s; trying the other field name", field)
            continue
        if want_mp3 and _format_refused(failure):
            with learned.lock:
                learned.mp3_refused = True
            log.warning("Gemini refused MP3; using WAV from now on")
            continue
        tries += 1
        if (status == 0 or _retryable(failure)) and tries < TRIES:
            sleep(2.0 * 2 ** (tries - 1))
            continue
        if status == 0:
            raise VoiceUnreachable(UNREACHABLE)
        _raise_for(failure)


def _audio_of(raw: bytes) -> Audio:
    """The last audio block of the answer, checked before anything is saved."""
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise VoiceError(BAD_AUDIO) from exc
    blocks = []
    steps = data.get("steps") if isinstance(data, dict) else None
    for step in steps if isinstance(steps, list) else []:
        if isinstance(step, dict) and step.get("type") == "model_output":
            blocks += [c for c in step.get("content") or [] if isinstance(c, dict) and c.get("type") == "audio"]
    if not blocks or not isinstance(blocks[-1].get("data"), str):
        raise VoiceError(BAD_AUDIO)
    block = blocks[-1]
    try:
        audio = base64.b64decode(block["data"], validate=False)
    except ValueError as exc:
        raise VoiceError(BAD_AUDIO) from exc
    mime = str(block.get("mime_type") or block.get("mimeType") or "").lower()
    return checked_audio(audio, mime)


def checked_audio(audio: bytes, mime: str = "") -> Audio:
    """WAV (RIFF) with its length, a plausible MP3, or raw 16-bit PCM wrapped as WAV."""
    if audio[:4] == b"RIFF" and audio[8:12] == b"WAVE":
        return Audio(audio, "audio/wav", wav_seconds(audio))
    if audio[:3] == b"ID3" or (len(audio) > 1 and audio[0] == 0xFF and audio[1] & 0xE0 == 0xE0):
        return Audio(audio, "audio/mpeg", mp3_seconds(audio))
    if audio and ("l16" in mime or "pcm" in mime):
        rate = re.search(r"rate=(\d+)", mime)
        return checked_audio(pcm_to_wav(audio, int(rate.group(1)) if rate else 24000))
    raise VoiceError(BAD_AUDIO)


_MP3_KBPS = {
    True: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),  # MPEG-1
    False: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),  # MPEG-2 and 2.5
}


def mp3_seconds(audio: bytes) -> float | None:
    """About how long an MP3 lasts, from its first frame's bit rate. None when unsure.

    Only for the lines the commands print: the files Google sends have one bit rate
    throughout, so size / bit rate is close enough.
    """
    start = 0
    if audio[:3] == b"ID3" and len(audio) >= 10:  # the tag's size: four 7-bit bytes
        size = 0
        for byte in audio[6:10]:
            if byte & 0x80:
                return None
            size = (size << 7) | byte
        start = 10 + size
    end = min(len(audio) - 3, start + 8192)  # the first frame follows the tag closely
    for at in range(start, max(start, end)):
        if audio[at] != 0xFF or audio[at + 1] & 0xE0 != 0xE0:
            continue
        version, layer = (audio[at + 1] >> 3) & 3, (audio[at + 1] >> 1) & 3
        index = audio[at + 2] >> 4
        if version == 1 or layer != 1 or index in (0, 15):
            continue  # not a layer III frame header
        kbps = _MP3_KBPS[version == 3][index]
        return round((len(audio) - at) * 8 / (kbps * 1000), 1)
    return None


def wav_seconds(audio: bytes) -> float:
    try:
        with wave.open(io.BytesIO(audio)) as w:
            return round(w.getnframes() / float(w.getframerate()), 2)
    except (wave.Error, EOFError, ZeroDivisionError, RuntimeError, ValueError) as exc:
        # RuntimeError: Python's wave on a RIFF whose chunk sizes are corrupt.
        raise VoiceError(BAD_AUDIO) from exc


def pcm_to_wav(pcm: bytes, rate: int = 24000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


# ---------- the voice ----------


def prebuilt(name: str) -> str | None:
    return next((v for v in PREBUILT if v.lower() == name.strip().lower()), None)


def cached_voice(conn: sqlite3.Connection, name: str) -> str | None:
    """The id this name resolved to before, without asking Google."""
    if prebuilt(name):
        return prebuilt(name)
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (RESOLVED_SETTING,)).fetchone()
    try:
        saved = json.loads(row["value"]) if row else None
    except ValueError:
        return None
    if isinstance(saved, dict) and saved.get("name") == name and isinstance(saved.get("id"), str):
        return saved["id"]
    return None


def resolve_voice(
    name: str,
    key: str | None = None,
    *,
    fallback: str = "Puck",
    conn: sqlite3.Connection | None = None,
    opener: Opener | None = None,
) -> str:
    """The voice id to send for this name. A prebuilt name is used as it is; another is
    looked up in the Extended Voice Library (and the answer kept in the settings table);
    when the lookup fails or finds nothing, the fallback is used and a warning logged."""
    if prebuilt(name):
        return prebuilt(name)  # type: ignore[return-value]
    if conn is not None:
        cached = cached_voice(conn, name)
        if cached:
            return cached
    key = key if key is not None else api_key()
    if not key:
        raise VoiceOff(NO_KEY)
    url = f"{BASE_URL}/voices?" + urllib.parse.urlencode({"search": name})
    status, raw = _send(_request(url, key), opener or urllib.request.urlopen)
    found = None
    if status == 200:
        found = _match_voice(raw, name)
    else:
        failure = _error_of(status, raw, key) if status else _Failure(0, "unreachable", "", "")
        _log_failure("voice lookup", failure)
        if status in (401, 403) or "API_KEY_INVALID" in failure.message:
            raise VoiceKeyRejected(KEY_REJECTED)
    if not found:
        log.warning("Voice %r not found; using %s instead", name, fallback)
        return prebuilt(fallback) or fallback
    if conn is not None:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (RESOLVED_SETTING, json.dumps({"name": name, "id": found})),
        )
        conn.commit()
    return found


def _match_voice(raw: bytes, name: str) -> str | None:
    """The id of the listed voice called `name`. The answer's shape is not documented
    precisely, so look for a list of voices wherever it is and accept a few spellings."""
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    entries = data if isinstance(data, list) else None
    if isinstance(data, dict):
        entries = next((v for k, v in data.items() if isinstance(v, list) and "voice" in k.lower()), None)
    wanted = name.strip().lower()
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        inner = entry.get("voice") if isinstance(entry.get("voice"), dict) else entry
        voice_id = inner.get("id") or inner.get("voice_id") or inner.get("name")
        if not isinstance(voice_id, str) or not voice_id:
            continue
        names = {
            str(inner.get(k, "")).strip().lower()
            for k in ("display_name", "displayName", "name", "id")
        } | {voice_id.rsplit("/", 1)[-1].lower()}
        if wanted in names:
            return voice_id
    return None
