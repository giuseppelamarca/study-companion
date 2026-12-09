"""Where the keywords, the Polish word and the story are in one recording.

A card costs one request to Google (the free tier allows ten a day), so one recording
holds, in this order: each keyword of the cartoon's chain alone, the Polish word, then the
story. The cartoon plays the keyword and word clips on its beats; the story reading starts
where the story does. They are found once, when the recording is saved, from its
silences: in these recordings the quiet between speech is very clean (peaks of 15-60 on a
16-bit scale, speech in the thousands), a pause tag or a new item leaves 0.4-0.8 s of it,
and two sentences only 0.15-0.4 s.

When the recording does not look like that, nothing is cut (`cut` returns None): the story
is then read from the very start, and the cartoon keeps the device voice for that card.

Pure: the standard library only (`wave` and `array`; no audioop in Python 3.13).
"""

from __future__ import annotations

import array
import io
import sys
import wave
from dataclasses import dataclass
from typing import Any

FRAME = 0.01  # seconds: the peak is measured per 10 ms
MIN_GAP = 0.45  # seconds of quiet between two parts (a sentence break is shorter)
# A known limit: a keyword whose own speech holds a pause of MIN_GAP or more (an ellipsis,
# a breath between two words) splits into two regions, every later part shifts by one and
# the checks below can still pass. Listen to the first real recordings of multi-word
# keywords before trusting them, and raise MIN_GAP if that happens.
MIN_REGION = 0.05  # shorter bursts are clicks or breaths, not speech
THRESHOLD_SHARE = 0.04  # quiet = under 4 % of the recording's 95th-percentile peak...
THRESHOLD_FLOOR = 200  # ...and never under this
PAD_BEFORE = 0.03
PAD_AFTER = 0.08
KEYWORD_SECONDS = (0.12, 3.0)
WORD_SECONDS = (0.12, 9.0)

Region = tuple[float, float]


@dataclass
class Clips:
    keywords: list[Region]
    word: Region
    story_at: float

    def to_json(self) -> dict[str, Any]:
        """What the page gets: seconds with 2 decimals."""
        return {
            "keywords": [[round(a, 2), round(b, 2)] for a, b in self.keywords],
            "word": [round(self.word[0], 2), round(self.word[1], 2)],
            "story_at": round(self.story_at, 2),
        }


def _peaks(wav_bytes: bytes) -> tuple[list[int], float]:
    """The peak of each 10 ms frame and the recording's length in seconds.
    Empty for anything that is not 16-bit PCM WAV."""
    try:
        with wave.open(io.BytesIO(wav_bytes)) as w:
            if w.getsampwidth() != 2 or w.getcomptype() != "NONE":
                return [], 0.0
            channels, rate = w.getnchannels(), w.getframerate()
            raw = w.readframes(w.getnframes())
    except (wave.Error, EOFError, RuntimeError, ValueError, OverflowError):
        # RuntimeError: Python's wave on a RIFF whose chunk sizes are corrupt.
        return [], 0.0
    if not rate:
        return [], 0.0
    pcm = array.array("h")
    pcm.frombytes(raw[: len(raw) - len(raw) % 2])
    if sys.byteorder == "big":
        pcm.byteswap()
    if channels > 1:
        pcm = pcm[::channels]  # the first channel is enough to find the silences
    step = max(1, int(rate * FRAME))
    peaks = [
        max(max(chunk), -min(chunk))
        for chunk in (pcm[i : i + step] for i in range(0, len(pcm), step))
        if chunk
    ]
    return peaks, len(pcm) / rate


def _threshold(peaks: list[int]) -> float:
    ordered = sorted(peaks)
    return max(THRESHOLD_FLOOR, ordered[int(len(ordered) * 0.95)] * THRESHOLD_SHARE)


def speech_regions(wav_bytes: bytes, min_gap: float = MIN_GAP) -> list[Region]:
    """[(start, end)] in seconds of the speech, parts split by at least `min_gap` of quiet."""
    peaks, _ = _peaks(wav_bytes)
    if not peaks:
        return []
    loud = _threshold(peaks)
    gap_frames = max(1, round(min_gap / FRAME))
    regions: list[Region] = []
    start = last = None
    for i, peak in enumerate(peaks):
        if peak <= loud:
            continue
        if start is not None and i - last - 1 >= gap_frames:
            regions.append((start * FRAME, (last + 1) * FRAME))
            start = None
        if start is None:
            start = i
        last = i
    if start is not None:
        regions.append((start * FRAME, (last + 1) * FRAME))
    return [(a, b) for a, b in regions if b - a >= MIN_REGION]


def wav_length(wav_bytes: bytes) -> float:
    return _peaks(wav_bytes)[1]


def cut(wav_bytes: bytes, n_keywords: int, min_gap: float = MIN_GAP) -> Clips | None:
    """The keyword clips, the Polish word's clip and where the story starts; None unless
    the recording clearly has that shape (see the module's docstring)."""
    if n_keywords < 1:
        return None
    peaks, length = _peaks(wav_bytes)
    if not peaks:
        return None
    regions = speech_regions(wav_bytes, min_gap)
    if len(regions) < n_keywords + 2:
        return None
    parts = regions[: n_keywords + 1]
    story = regions[n_keywords + 1]
    for a, b in parts[:-1]:
        if not KEYWORD_SECONDS[0] <= b - a <= KEYWORD_SECONDS[1]:
            return None
    a, b = parts[-1]
    if not WORD_SECONDS[0] <= b - a <= WORD_SECONDS[1]:
        return None
    following = parts[1:] + [story]
    if any(nxt[0] - end < min_gap - 1e-6 for (_, end), nxt in zip(parts, following)):
        return None
    if story[0] >= length / 2:
        return None
    padded: list[Region] = []
    previous_end = 0.0
    for (a, b), nxt in zip(parts, following):
        start = max(previous_end, a - PAD_BEFORE, 0.0)
        end = min(b + PAD_AFTER, nxt[0] - PAD_BEFORE, length)
        padded.append((start, end))
        previous_end = end
    story_at = max(previous_end, story[0] - PAD_BEFORE)
    return Clips(keywords=padded[:-1], word=padded[-1], story_at=story_at)


def from_json(value: Any, n_keywords: int) -> dict[str, Any] | None:
    """Stored clips as the page gets them, or None when they are missing or do not fit
    the card (a different number of keywords)."""
    if not isinstance(value, dict):
        return None
    keywords, word, story_at = value.get("keywords"), value.get("word"), value.get("story_at")

    def pair(p: Any) -> bool:
        return isinstance(p, list) and len(p) == 2 and all(isinstance(x, (int, float)) for x in p)

    if (
        not isinstance(keywords, list)
        or len(keywords) != n_keywords
        or not all(pair(k) for k in keywords)
        or not pair(word)
        or not isinstance(story_at, (int, float))
    ):
        return None
    return {"keywords": keywords, "word": word, "story_at": story_at}
