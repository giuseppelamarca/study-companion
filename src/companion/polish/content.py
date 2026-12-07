"""The content that ships with the app: the grammar lessons and the word pool.

Both live as JSON files under `data/`, written by hand (or by a model) and checked by the
rules in this file. Nothing here calls Claude and nothing here needs the other modules, so
the file also runs on its own as a checker:

    python3 src/companion/polish/content.py            # check everything
    python3 src/companion/polish/content.py FILE...    # check these files only

Grammar: `data/grammar/NN-<section id>.json`, one file per section, shown in file order.
Each lesson teaches one rule with the same idea as the word cards: a chain of keywords that
sound like the things to remember (endings, particles, question words), a story that meets
the keywords in order and ends by showing what the rule is for, and a cartoon of the story.

Word pool: `data/pool/<level>-NN-<theme>.json`, lists of words waiting to be learned. The
daily job takes its words from the pool, at the learner's level, before letting Claude
choose freely.
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

# The language the lessons, translations and keywords are written in.
LANGUAGE = "Italian"
LEVELS = ("A1", "A2", "B1", "B2", "C1")
PARTS_OF_SPEECH = (
    "noun", "verb", "adjective", "adverb", "preposition", "conjunction", "phrase", "other"
)

DATA_DIR = Path(__file__).parent / "data"
GRAMMAR_DIR = DATA_DIR / "grammar"
POOL_DIR = DATA_DIR / "pool"

SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
POLISH_WORD = re.compile(r"^[a-ząćęłńóśźż]+(?:[ -][a-ząćęłńóśźż]+){0,3}$")
MAX_CHAIN = 4
MAX_BANNER = 28


def normalize(word: str) -> str:
    """Same canonical form as db.normalize_word: NFC, trimmed, lower case, single spaces."""
    return " ".join(unicodedata.normalize("NFC", word).strip().lower().split())


# ---------- checks ----------

def _text(problems: list[str], where: str, obj: dict, key: str, limit: int, required: bool = True) -> str:
    value = obj.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not value.strip():
        problems.append(f"{where}: '{key}' must be a non-empty text")
        return ""
    if len(value) > limit:
        problems.append(f"{where}: '{key}' is {len(value)} characters, the limit is {limit}")
    return value


def _only(problems: list[str], where: str, obj: dict, allowed: set[str]) -> None:
    extra = set(obj) - allowed
    if extra:
        problems.append(f"{where}: unknown field(s) {sorted(extra)}")


def check_lesson(lesson: Any, where: str = "lesson") -> list[str]:
    """The problems with one grammar lesson; an empty list means it can be shown."""
    problems: list[str] = []
    if not isinstance(lesson, dict):
        return [f"{where}: must be an object"]
    _only(problems, where, lesson, {
        "id", "title", "level", "summary", "explanation", "tables", "chain", "story",
        "art_direction", "banner", "examples", "pitfalls",
    })
    lesson_id = lesson.get("id")
    if not isinstance(lesson_id, str) or not SLUG.match(lesson_id) or len(lesson_id) > 40:
        problems.append(f"{where}: 'id' must be a slug like 'narzednik-singolare' (a-z, 0-9, -; max 40)")
    else:
        where = f"lesson {lesson_id}"
    _text(problems, where, lesson, "title", 70)
    if lesson.get("level") not in LEVELS:
        problems.append(f"{where}: 'level' must be one of {LEVELS}")
    _text(problems, where, lesson, "summary", 200)
    _text(problems, where, lesson, "explanation", 900)
    _text(problems, where, lesson, "art_direction", 600)
    _text(problems, where, lesson, "banner", MAX_BANNER)

    tables = lesson.get("tables", [])
    if not isinstance(tables, list) or len(tables) > 3:
        problems.append(f"{where}: 'tables' must be a list of at most 3 tables")
        tables = []
    for n, table in enumerate(tables, 1):
        at = f"{where}, table {n}"
        if not isinstance(table, dict):
            problems.append(f"{at}: must be an object")
            continue
        _only(problems, at, table, {"caption", "headers", "rows"})
        _text(problems, at, table, "caption", 80)
        headers, rows = table.get("headers"), table.get("rows")
        if not isinstance(headers, list) or not 2 <= len(headers) <= 8:
            problems.append(f"{at}: 'headers' must list 2 to 8 column titles")
            continue
        if not isinstance(rows, list) or not 1 <= len(rows) <= 14:
            problems.append(f"{at}: 'rows' must hold 1 to 14 rows")
            continue
        for r, row in enumerate(rows, 1):
            if not isinstance(row, list) or len(row) != len(headers):
                problems.append(f"{at}, row {r}: must have {len(headers)} cells like the headers")
            elif not all(isinstance(cell, str) for cell in row):
                problems.append(f"{at}, row {r}: every cell must be text")
        if not all(isinstance(h, str) for h in headers):
            problems.append(f"{at}: every header must be text (use \"\" for an empty corner)")

    chain = lesson.get("chain")
    keywords: list[str] = []
    if not isinstance(chain, list) or not 1 <= len(chain) <= MAX_CHAIN:
        problems.append(f"{where}: 'chain' must hold 1 to {MAX_CHAIN} links")
    else:
        for n, link in enumerate(chain, 1):
            at = f"{where}, chain link {n}"
            if not isinstance(link, dict):
                problems.append(f"{at}: must be an object")
                continue
            _only(problems, at, link, {"part", "keyword", "stands_for"})
            _text(problems, at, link, "part", 24)
            _text(problems, at, link, "stands_for", 80)
            keyword = _text(problems, at, link, "keyword", 24)
            if keyword:
                keywords.append(keyword)

    story = _text(problems, where, lesson, "story", 700)
    position = 0
    for keyword in keywords:
        found = story.find(keyword.upper(), position)
        if found < 0:
            problems.append(
                f"{where}: the story must contain the keyword {keyword.upper()} in CAPITALS, "
                "and the keywords must come in the order of the chain"
            )
            break
        position = found + len(keyword)

    examples = lesson.get("examples")
    if not isinstance(examples, list) or not 3 <= len(examples) <= 6:
        problems.append(f"{where}: 'examples' must hold 3 to 6 examples")
    else:
        for n, example in enumerate(examples, 1):
            at = f"{where}, example {n}"
            if not isinstance(example, dict):
                problems.append(f"{at}: must be an object")
                continue
            _only(problems, at, example, {"pl", "it", "highlight"})
            polish = _text(problems, at, example, "pl", 140)
            _text(problems, at, example, "it", 160)
            highlight = example.get("highlight")
            if highlight is not None and (not isinstance(highlight, str) or highlight not in polish):
                problems.append(f"{at}: 'highlight' must be a piece of the Polish sentence, copied exactly")

    pitfalls = lesson.get("pitfalls", [])
    if not isinstance(pitfalls, list) or len(pitfalls) > 4:
        problems.append(f"{where}: 'pitfalls' must be a list of at most 4 texts")
    else:
        for n, pitfall in enumerate(pitfalls, 1):
            if not isinstance(pitfall, str) or not pitfall.strip() or len(pitfall) > 260:
                problems.append(f"{where}, pitfall {n}: must be a text of at most 260 characters")
    return problems


def check_section(section: Any, where: str = "section") -> list[str]:
    problems: list[str] = []
    if not isinstance(section, dict):
        return [f"{where}: must be an object"]
    _only(problems, where, section, {"id", "title", "intro", "lessons"})
    section_id = section.get("id")
    if not isinstance(section_id, str) or not SLUG.match(section_id):
        problems.append(f"{where}: 'id' must be a slug (a-z, 0-9, -)")
    _text(problems, where, section, "title", 60)
    _text(problems, where, section, "intro", 320)
    lessons = section.get("lessons")
    if not isinstance(lessons, list) or not lessons:
        problems.append(f"{where}: 'lessons' must be a non-empty list")
        return problems
    for n, lesson in enumerate(lessons, 1):
        problems += check_lesson(lesson, f"{where}, lesson {n}")
    return problems


def check_pool_entry(entry: Any, where: str = "entry") -> list[str]:
    problems: list[str] = []
    if not isinstance(entry, dict):
        return [f"{where}: must be an object"]
    _only(problems, where, entry, {"polish", "translation", "part_of_speech", "level"})
    polish = entry.get("polish")
    if not isinstance(polish, str) or polish != normalize(polish) or not POLISH_WORD.match(polish):
        problems.append(
            f"{where}: 'polish' must be a lower-case dictionary form in Polish letters "
            f"(got {polish!r})"
        )
    else:
        where = f"'{polish}'"
    _text(problems, where, entry, "translation", 60)
    if entry.get("part_of_speech") not in PARTS_OF_SPEECH:
        problems.append(f"{where}: 'part_of_speech' must be one of {PARTS_OF_SPEECH}")
    if entry.get("level") not in LEVELS:
        problems.append(f"{where}: 'level' must be one of {LEVELS}")
    return problems


def _read(path: Path) -> tuple[Any, list[str]]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), []
    except (OSError, ValueError) as exc:
        return None, [f"{path.name}: cannot be read as JSON ({exc})"]


def check_grammar_file(path: Path) -> list[str]:
    data, problems = _read(path)
    if problems:
        return problems
    problems = check_section(data, path.name)
    if isinstance(data, dict) and isinstance(data.get("id"), str):
        if not re.fullmatch(rf"\d\d-{re.escape(data['id'])}\.json", path.name):
            problems.append(f"{path.name}: the file must be named NN-{data['id']}.json")
    return problems


def check_pool_file(path: Path) -> list[str]:
    data, problems = _read(path)
    if problems:
        return problems
    if not isinstance(data, list) or not data:
        return [f"{path.name}: must be a non-empty list of words"]
    for n, entry in enumerate(data, 1):
        problems += [f"{path.name}: {p}" for p in check_pool_entry(entry, f"entry {n}")]
    level = path.name.split("-")[0].upper()
    if level in LEVELS:
        wrong = [e.get("polish") for e in data if isinstance(e, dict) and e.get("level") != level]
        if wrong:
            problems.append(f"{path.name}: every word must have level {level}; these do not: {wrong[:8]}")
    return problems


def check_all(grammar_dir: Path | None = None, pool_dir: Path | None = None) -> list[str]:
    """Every problem in the shipped content, including duplicates across files."""
    grammar_dir, pool_dir = grammar_dir or GRAMMAR_DIR, pool_dir or POOL_DIR
    problems: list[str] = []
    seen_lessons: dict[str, str] = {}
    seen_sections: dict[str, str] = {}
    for path in sorted(grammar_dir.glob("*.json")):
        problems += check_grammar_file(path)
        data, _ = _read(path)
        if not isinstance(data, dict):
            continue
        section_id = data.get("id")
        if isinstance(section_id, str):
            if section_id in seen_sections:
                problems.append(f"{path.name}: section id also used in {seen_sections[section_id]}")
            seen_sections[section_id] = path.name
        lessons = data.get("lessons")
        for lesson in lessons if isinstance(lessons, list) else []:
            lesson_id = lesson.get("id") if isinstance(lesson, dict) else None
            if lesson_id in seen_lessons:
                problems.append(f"{path.name}: lesson id '{lesson_id}' also used in {seen_lessons[lesson_id]}")
            elif isinstance(lesson_id, str):
                seen_lessons[lesson_id] = path.name
    seen_words: dict[str, str] = {}
    for path in sorted(pool_dir.glob("*.json")):
        problems += check_pool_file(path)
        data, _ = _read(path)
        for entry in data if isinstance(data, list) else []:
            word = entry.get("polish") if isinstance(entry, dict) else None
            if not isinstance(word, str):
                continue
            if word in seen_words:
                problems.append(f"{path.name}: '{word}' is a duplicate (also in {seen_words[word]})")
            else:
                seen_words[word] = path.name
    return problems


# ---------- loading (the app trusts only content that passes the checks) ----------

def load_grammar(grammar_dir: Path | None = None) -> list[dict[str, Any]]:
    """The sections in file order. A file or a lesson with problems is left out."""
    grammar_dir = grammar_dir or GRAMMAR_DIR
    sections: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in sorted(grammar_dir.glob("*.json")):
        data, problems = _read(path)
        if problems or not isinstance(data, dict) or not isinstance(data.get("lessons"), list):
            continue
        lessons = []
        for lesson in data["lessons"]:
            if check_lesson(lesson) or lesson["id"] in seen:
                continue
            seen.add(lesson["id"])
            lessons.append(lesson)
        if lessons and isinstance(data.get("id"), str):
            sections.append({
                "id": data["id"],
                "title": str(data.get("title") or data["id"]),
                "intro": str(data.get("intro") or ""),
                "lessons": lessons,
            })
    return sections


def load_pool(pool_dir: Path | None = None) -> list[dict[str, str]]:
    """Every valid pool word once, the files of one level taken in turn so themes mix."""
    pool_dir = pool_dir or POOL_DIR
    by_level: dict[str, list[list[dict[str, str]]]] = {}
    for path in sorted(pool_dir.glob("*.json")):
        data, problems = _read(path)
        if problems or not isinstance(data, list):
            continue
        words = [e for e in data if not check_pool_entry(e)]
        if words:
            by_level.setdefault(words[0]["level"], []).append(words)
    pool: list[dict[str, str]] = []
    seen: set[str] = set()
    for level in LEVELS:
        files = by_level.get(level, [])
        for i in range(max((len(f) for f in files), default=0)):
            for words in files:
                if i < len(words) and words[i]["polish"] not in seen:
                    seen.add(words[i]["polish"])
                    pool.append(words[i])
    return pool


def main(argv: list[str]) -> int:
    if argv:
        problems = []
        for name in argv:
            path = Path(name)
            in_pool = path.resolve().parent.name == "pool"
            problems += check_pool_file(path) if in_pool else check_grammar_file(path)
    else:
        problems = check_all()
    for problem in problems:
        print(problem)
    sections = load_grammar()
    pool = load_pool()
    per_level = {level: sum(1 for w in pool if w["level"] == level) for level in LEVELS}
    print(
        f"{len(problems)} problem(s). Usable now: {len(sections)} grammar sections with "
        f"{sum(len(s['lessons']) for s in sections)} lessons; {len(pool)} pool words "
        f"{ {k: v for k, v in per_level.items() if v} }"
    )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
