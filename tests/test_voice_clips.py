"""Finding the keywords, the Polish word and the story in one recording (voice/clips.py),
on synthetic WAVs: tone bursts over a low noise floor, with silences between them."""

from __future__ import annotations

import array
import io
import math
import random
import time
import wave

import pytest

from companion.voice import clips, script

RATE = 24000


def recording(parts: list[tuple[float, float]], length: float, noise: int = 40, seed: int = 1) -> bytes:
    """A WAV of `length` seconds: a 300 Hz tone (peak 8000) during each (start, end), a
    noise floor of +-`noise` elsewhere (real recordings: peaks of 15-60 in the silences)."""
    rng = random.Random(seed)
    pcm = array.array("h", (rng.randint(-noise, noise) for _ in range(int(length * RATE))))
    for start, end in parts:
        for i in range(int(start * RATE), min(len(pcm), int(end * RATE))):
            pcm[i] = int(8000 * math.sin(2 * math.pi * 300 * i / RATE))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    return out.getvalue()


def card_parts(n_keywords: int, keyword: float = 0.4, gap: float = 0.6, word: float = 0.7,
               story: float = 8.0, sentence_gap: float = 0.25) -> tuple[list[tuple[float, float]], float]:
    """Keywords, the word, then a story of four sentences with short breaks between them."""
    parts, t = [], 0.3
    for _ in range(n_keywords):
        parts.append((t, t + keyword))
        t += keyword + gap
    parts.append((t, t + word))
    t += word + gap
    sentence = (story - 3 * sentence_gap) / 4
    for _ in range(4):
        parts.append((t, t + sentence))
        t += sentence + sentence_gap
    return parts, t + 0.5


def near(a: float, b: float, within: float = 0.02) -> bool:
    return abs(a - b) <= within


def test_the_regions_are_the_bursts_and_short_breaks_stay_inside_one():
    wav = recording([(0.2, 0.6), (1.3, 1.8), (2.5, 3.5), (3.7, 5.0)], 6.0)
    regions = clips.speech_regions(wav)
    assert len(regions) == 3  # the 0.2 s break between the last two is a sentence break
    for (a, b), (x, y) in zip(regions, [(0.2, 0.6), (1.3, 1.8), (2.5, 5.0)]):
        assert near(a, x) and near(b, y)
    # With a shorter gap, the sentence break splits too.
    assert len(clips.speech_regions(wav, min_gap=0.15)) == 4


def test_silence_noise_or_something_else_has_no_regions():
    assert clips.speech_regions(recording([], 2.0)) == []
    assert clips.speech_regions(b"ID3 not a wav") == []
    assert clips.speech_regions(b"") == []


@pytest.mark.parametrize("n", [1, 3, 5])
def test_the_cut_finds_each_keyword_the_word_and_the_story(n):
    parts, length = card_parts(n)
    found = clips.cut(recording(parts, length), n)
    assert found is not None and len(found.keywords) == n
    for (a, b), (x, y) in zip(found.keywords + [found.word], parts[: n + 1]):
        # Padded a little: 0.03 s before, 0.08 s after.
        assert near(a, x - clips.PAD_BEFORE) and near(b, y + clips.PAD_AFTER)
    assert near(found.story_at, parts[n + 1][0] - clips.PAD_BEFORE)
    page = found.to_json()
    assert set(page) == {"keywords", "word", "story_at"} and len(page["keywords"]) == n
    assert all(round(x, 2) == x for pair in page["keywords"] + [page["word"]] for x in pair)


def test_padding_never_overlaps_and_never_starts_before_zero():
    # Keywords from the very first moment, gaps just over the minimum.
    parts, length = card_parts(3, gap=0.47)
    parts[0] = (0.0, parts[0][1])
    found = clips.cut(recording(parts, length), 3)
    assert found is not None
    spans = found.keywords + [found.word]
    assert spans[0][0] == 0.0
    for (a, b), (c, _) in zip(spans, spans[1:]):
        assert a < b <= c
    assert spans[-1][1] <= found.story_at


def test_a_keyword_of_two_words_stays_one_clip():
    parts, length = card_parts(2)
    a, b = parts[0]
    parts[0:1] = [(a, a + 0.15), (a + 0.35, b)]  # "gatto nero": a 0.2 s break inside
    found = clips.cut(recording(parts, length), 2)
    assert found is not None and near(found.keywords[0][0], a - 0.03) and near(found.keywords[0][1], b + 0.08)


def test_too_few_regions_is_refused():
    parts, length = card_parts(3)
    assert clips.cut(recording(parts, length), 6) is None
    assert clips.cut(recording(parts, length), 0) is None
    assert clips.cut(recording([], 3.0), 1) is None
    assert clips.cut(b"ID3 an mp3", 1) is None


def test_keywords_closer_than_the_minimum_gap_merge_and_are_refused():
    parts, length = card_parts(2, gap=0.3)  # the keywords and the word run together
    assert clips.cut(recording(parts, length), 2) is None


@pytest.mark.parametrize("keyword", [0.08, 3.5])
def test_a_keyword_too_short_or_too_long_is_refused(keyword):
    parts, length = card_parts(2, story=20.0)
    a, _ = parts[1]
    parts[1] = (a, a + keyword)
    # Keep the gaps: move everything after it.
    shift = keyword - 0.4
    parts[2:] = [(x + shift, y + shift) for x, y in parts[2:]]
    assert clips.cut(recording(parts, length + shift), 2) is None
    assert clips.cut(recording(*card_parts(2, story=20.0)), 2) is not None


@pytest.mark.parametrize("word", [0.08, 9.5])
def test_a_word_too_short_or_too_long_is_refused(word):
    assert clips.cut(recording(*card_parts(1, word=word, story=30.0)), 1) is None


def test_a_story_that_starts_after_the_middle_is_refused():
    # A long "word" then a short story: most likely the pauses were not where we think.
    assert clips.cut(recording(*card_parts(3, word=8.0, story=2.0)), 3) is None


def test_a_click_alone_in_a_long_silence_is_not_a_region():
    parts, length = card_parts(1, gap=1.2)
    end = parts[0][1]
    parts.insert(1, (end + 0.55, end + 0.57))  # 20 ms, with more than MIN_GAP on both sides
    found = clips.cut(recording(parts, length), 1)
    assert found is not None and near(found.keywords[0][1], end + clips.PAD_AFTER)
    assert near(found.word[0], parts[2][0] - clips.PAD_BEFORE)


def test_a_wav_with_corrupt_headers_never_raises():
    # Python's wave raises RuntimeError on some corrupt chunk sizes; a cut must not.
    from companion.voice import gemini
    good = recording(*card_parts(3))[:2000]
    rng = random.Random(7)
    for _ in range(1500):
        bad = bytearray(good)
        for _ in range(rng.randint(1, 6)):
            bad[rng.randrange(0, 60)] = rng.randrange(256)
        bad = bytes(bad)
        assert clips.cut(bad, 3) is None or isinstance(clips.cut(bad, 3), clips.Clips)
        clips.speech_regions(bad)
        try:
            gemini.wav_seconds(bad)
        except gemini.VoiceError:
            pass  # a corrupt recording is a VoiceError(BAD_AUDIO), which the callers catch


def test_a_minute_of_recording_is_cut_in_well_under_a_second():
    parts, length = card_parts(5, story=55.0)
    wav = recording(parts, length)
    started = time.perf_counter()
    assert clips.cut(wav, 5) is not None
    assert time.perf_counter() - started < 1.0


def test_stored_clips_are_checked_against_the_card():
    good = {"keywords": [[0.1, 0.5], [1.0, 1.4]], "word": [2.0, 2.6], "story_at": 3.1}
    assert clips.from_json(good, 2) == good
    assert clips.from_json(good, 3) is None
    assert clips.from_json(None, 2) is None
    assert clips.from_json(good | {"word": [1]}, 2) is None
    assert clips.from_json(good | {"story_at": "3"}, 2) is None


# ---------- the items recorded before the story ----------


def test_keywords_are_written_the_way_the_cartoon_says_them():
    assert script.speakable("POLLO") == "Pollo"
    assert script.speakable("bava (drool)") == "bava"
    assert script.speakable("Gatto NERO") == "Gatto NERO"
    assert script.speakable("<gasp>EMMA") == "Emma"


def test_the_lead_items_are_one_word_sentences_with_a_long_pause():
    lead = script.lead_segments(["POLLO", "bava (drool)", "Ciao!"], "Piszę długopisem.")
    assert lead == [
        {"text": "Pollo. <long pause>", "style": script.KEYWORD_STYLE},
        {"text": "bava. <long pause>", "style": script.KEYWORD_STYLE},
        {"text": "Ciao! <long pause>", "style": script.KEYWORD_STYLE},
        {"text": "Piszę długopisem. <long pause>", "style": script.POLISH_STYLE},
    ]
    assert script.KEYWORD_STYLE == "clear and bright, unhurried"
    assert script.POLISH_STYLE == "clear, a little slower"
    assert all(set(script.tags_in(s["text"])) <= script.TAGS for s in lead)
