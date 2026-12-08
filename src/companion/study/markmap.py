"""The mind map made from the reader's marks: he decides the structure, the AI only shortens.

The map is the session's title, then the headings above the passages he marked, then the
marked passages themselves. Everything here is decided from the marks alone and the same
marks always give the same map. The only thing asked of the model is a short keyword for
each heading and passage, and a keyword, once written, never changes.

What is kept per session (the map's `data`, stored as JSON):

    {"version": 1, "built_at": iso time,
     "order": [mark ids, in reading order],
     "parents": {heading key: {"heading": full text, "label": keyword, "by": "ai" | "auto"}},
     "children": {str(mark id): {"parent": heading key, "label": keyword, "by": "ai" | "auto",
                                 "q": fingerprint of the quote}}}

Mark ids can come back: SQLite gives a new mark the id of the last one when that was
deleted. The fingerprint tells such a new mark from the old one, so it never inherits the
old passage's keyword or place.

"auto" keywords are the first words, used until the model has written one (and asked for
again on the next build). The text, note and colour of each mark are read live whenever the
map is shown, so a changed note shows at once.

Pure functions only: no database, no model.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any, Iterable, Mapping, Sequence

VERSION = 1
MAX_LABEL_WORDS = 5
MAX_LABEL_CHARS = 40
MAX_HEADING_CHARS = 200
LABEL_QUOTE_CHARS = 1500
LABEL_NOTE_CHARS = 500
LABEL_EXAMPLE_CHARS = 200
LABEL_EXAMPLES = 3
LABEL_TAKEN = 30  # keywords already used under the same heading, sent to avoid repeats
LABEL_BATCH = 80  # items per request
OTHER_LABEL = "Other marks"  # the passages with no heading found above them
FALLBACK_WORDS = 4
MAX_SAME_LABEL = 2  # items in one answer that may share a keyword
ELLIPSIS = "…"

LABEL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["labels"],
    "properties": {
        "labels": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "label"],
                "properties": {
                    "id": {"type": "string", "maxLength": 20},
                    "label": {"type": "string", "maxLength": 80},
                },
            },
        }
    },
}

# What to strip from around a keyword: quotes, brackets and Markdown emphasis.
WRAPPERS = "\"'`*_“”‘’„«»‹›()[]{}<>"
TRAILING = ".,;:!?。，；：！？"
HEADING_PARTS = (": ", " – ", " — ", " - ")
# Invisible characters that differ between the page and its copy (soft hyphen, zero-width).
INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u200b\u200c\u200d\u2060\ufeff"))
# A hyphen inside a word, or at the end of a line in a PDF ("Calcu- late"): left out of
# the key, so "token-cost", "token- cost" and "tokencost" are one heading.
WORD_HYPHEN = re.compile(r"(?<=\w)[-\u2010\u2011]\s*(?=\w)")
TAG = re.compile(r"</?[A-Za-z][^<>]{0,60}>")


# --- headings ------------------------------------------------------------------


def heading_key(text: str) -> str:
    """Headings that differ only in case, spacing or hyphenation are the same heading."""
    text = unicodedata.normalize("NFKC", text).translate(INVISIBLE)
    return " ".join(WORD_HYPHEN.sub("", text).casefold().split())


def fingerprint(quote: str) -> str:
    """Which passage a map entry was made for (see the module's notes)."""
    text = " ".join(unicodedata.normalize("NFC", quote).split())
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def same_mark(entry: Any, mark: Mapping[str, Any]) -> bool:
    """Whether a map entry is for this mark, not for a deleted one with the same id."""
    q = entry.get("q") if isinstance(entry, dict) else None
    return not isinstance(q, str) or q == fingerprint(mark["quote"])


def _anchor(mark: Mapping[str, Any]) -> dict[str, Any]:
    anchor = mark["anchor"]
    if isinstance(anchor, str):
        try:
            anchor = json.loads(anchor or "{}")
        except ValueError:
            return {}
    return anchor if isinstance(anchor, dict) else {}


def heading_of(mark: Mapping[str, Any]) -> tuple[str, str]:
    """(key, full text) of the heading above a text mark; ("", "") when none is known."""
    heading = _anchor(mark).get("heading")
    if not isinstance(heading, dict) or not isinstance(heading.get("text"), str):
        return "", ""
    text = " ".join(heading["text"].split())[:MAX_HEADING_CHARS]
    key = heading_key(text)
    return (key, text) if key else ("", "")


# --- order ---------------------------------------------------------------------


def _unique(ids: Iterable[int], allowed: set[int]) -> list[int]:
    seen: set[int] = set()
    out = []
    for i in ids:
        if i in allowed and i not in seen:
            seen.add(i)
            out.append(i)
    return out


def sequence(
    previous_order: Sequence[int], current_ids: Iterable[int], page_order: Sequence[int] = ()
) -> list[int]:
    """One stable reading order of the marks.

    The previous order is kept. The marks the page shows now (page_order) are put in page
    order among the places they already held, so marks on other screens never move. A new
    mark on the page goes next to its neighbour there; any other new mark goes after the
    mark made just before it. Nothing changed: the same list comes back.
    """
    current = set(current_ids)
    base = _unique(previous_order, current)
    placed = set(base)
    page = _unique(page_order, current)

    # Marks on the page now take the places they held, in the page's order.
    known = [i for i in page if i in placed]
    known_set = set(known)
    slots = [k for k, i in enumerate(base) if i in known_set]
    for k, i in zip(slots, known):
        base[k] = i

    # New marks on the page: right after the one before them on the page, or else right
    # before the one after them.
    for n, i in enumerate(page):
        if i in placed:
            continue
        at = None
        for j in reversed(page[:n]):
            if j in placed:
                at = base.index(j) + 1
                break
        if at is None:
            for j in page[n + 1 :]:
                if j in placed:
                    at = base.index(j)
                    break
        if at is None:
            at = _after_earlier(base, i)
        base.insert(at, i)
        placed.add(i)

    # Other new marks (other screens, or from the iPad): after the mark made just before.
    for i in sorted(current - placed):
        base.insert(_after_earlier(base, i), i)
        placed.add(i)
    return base


def _after_earlier(base: list[int], mark_id: int) -> int:
    """The place right after the greatest smaller id in base, or the front."""
    best, at = None, 0
    for k, j in enumerate(base):
        if j < mark_id and (best is None or j > best):
            best, at = j, k + 1
    return at


# --- keywords ------------------------------------------------------------------


def _fit(words: list[str], limit: int = MAX_LABEL_CHARS) -> tuple[str, bool]:
    """At most MAX_LABEL_WORDS words and `limit` characters, cut on a word boundary.
    Also says whether anything was cut."""
    cut = len(words) > MAX_LABEL_WORDS
    words = words[:MAX_LABEL_WORDS]
    while len(words) > 1 and len(" ".join(words)) > limit:
        words = words[:-1]
        cut = True
    text = " ".join(words)
    if len(text) > limit:  # one very long word
        return text[: limit - 1] + ELLIPSIS, True
    return text, cut


def _strip(value: str) -> str:
    while True:
        before = value
        value = value.strip()
        value = value.rstrip(TRAILING).strip()
        if len(value) >= 1 and value[0] in WRAPPERS:
            value = value[1:]
        if len(value) >= 1 and value[-1] in WRAPPERS:
            value = value[:-1]
        if value == before:
            return value


def clean_label(value: Any) -> str | None:
    """A keyword as the model wrote it, made safe to show: None when nothing usable is left."""
    if not isinstance(value, str):
        return None
    value = unicodedata.normalize("NFC", value)
    # No markup and nothing invisible: tags and control or format characters go.
    value = TAG.sub(" ", value)
    value = "".join(
        " " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else c
        for c in value
        if unicodedata.category(c) not in ("Cf", "Cs", "Co", "Cn")
    )
    value = _strip(" ".join(value.split()))
    if not value:
        return None
    text, cut = _fit(value.split())
    if cut:
        text = _no_dangling_end(text)
    return _strip(text) or None


# Little words a cut label must not end on: "Different ways to send an" -> "Different ways to send".
DANGLING = frozenset(
    "a an the of to in on at by for from with and or as is are that which "
    "il lo la i gli le un uno una di da con su per tra fra e o che del dello della dei degli delle "
    "al allo alla ai agli alle nel nello nella nei negli nelle sul sullo sulla "
    "w z na do od po za o i oraz lub że u".split()
)


def _no_dangling_end(text: str) -> str:
    words = text.split()
    while len(words) > 2 and words[-1].lower() in DANGLING:
        words.pop()
    return " ".join(words)


def fallback_heading_label(text: str) -> str:
    """A heading without its subtitle: "Image token cost: Calculate…" -> "Image token cost"."""
    text = " ".join(text.split())
    cuts = [text.find(sep) for sep in HEADING_PARTS if text.find(sep) >= 2]
    if cuts:
        text = text[: min(cuts)]
    return clean_label(text) or clean_label(text.replace("*", " ")) or "Heading"


def fallback_quote_label(quote: str) -> str:
    """The first words of a passage, with "…" when there is more."""
    words = _strip(unicodedata.normalize("NFC", " ".join(quote.split()))).split()
    if not words:
        return "Marked passage"
    more = len(words) > FALLBACK_WORDS
    text, cut = _fit(words[:FALLBACK_WORDS], MAX_LABEL_CHARS - 1)
    text = _strip(text) or text
    if (more or cut) and not text.endswith(ELLIPSIS):
        text += ELLIPSIS
    return text


# --- building ------------------------------------------------------------------


def empty() -> dict[str, Any]:
    return {"version": VERSION, "built_at": "", "order": [], "parents": {}, "children": {}}


def plan(
    previous: Mapping[str, Any] | None,
    marks: Sequence[Mapping[str, Any]],
    page_order: Sequence[int] = (),
    built_at: str = "",
) -> tuple[dict[str, Any], list[tuple[str, Any]]]:
    """The map for these marks (text marks with a quote), keeping what the previous map had.

    Returns the new data, with first-words keywords where none was written yet, and the
    items to ask the model about: ("h", heading key) and ("m", mark id), in map order.
    """
    previous = previous if isinstance(previous, Mapping) else empty()
    old_parents = previous.get("parents") if isinstance(previous.get("parents"), dict) else {}
    old_children = previous.get("children") if isinstance(previous.get("children"), dict) else {}
    by_id = {int(m["id"]): m for m in marks}
    # An entry whose id now belongs to another passage is dropped: that mark is new.
    reused = {i for i, m in by_id.items() if not same_mark(old_children.get(str(i)), m)}
    old_children = {k: c for k, c in old_children.items() if not (k.isdecimal() and int(k) in reused)}
    old_order = [
        i for i in previous.get("order") or []
        if isinstance(i, int) and not isinstance(i, bool) and i not in reused
    ]

    order = sequence(old_order, by_id, page_order)
    parents: dict[str, dict[str, Any]] = {}
    children: dict[str, dict[str, Any]] = {}
    for mark_id in order:
        key, text = heading_of(by_id[mark_id])
        old = old_children.get(str(mark_id))
        q = fingerprint(by_id[mark_id]["quote"])
        if _usable(old):
            child = {"parent": key, "label": old["label"], "by": old["by"], "q": q}
        else:
            child = {"parent": key, "label": fallback_quote_label(by_id[mark_id]["quote"]),
                     "by": "auto", "q": q}
        children[str(mark_id)] = child
        if key and key not in parents:
            was = old_parents.get(key)
            if _usable(was):
                heading = was.get("heading") if isinstance(was.get("heading"), str) else text
                parents[key] = {"heading": heading or text, "label": was["label"], "by": was["by"]}
            else:
                parents[key] = {"heading": text, "label": fallback_heading_label(text), "by": "auto"}

    pending: list[tuple[str, Any]] = [("h", k) for k, p in parents.items() if p["by"] != "ai"]
    pending += [("m", int(i)) for i, c in children.items() if c["by"] != "ai"]
    data = {
        "version": VERSION,
        "built_at": built_at,
        "order": order,
        "parents": parents,
        "children": children,
    }
    return data, pending


def _usable(entry: Any) -> bool:
    return (
        isinstance(entry, dict)
        and isinstance(entry.get("label"), str)
        and bool(entry["label"])
        and entry.get("by") in ("ai", "auto")
    )


def batches(pending: Sequence[tuple[str, Any]], size: int = LABEL_BATCH) -> list[list[tuple[str, Any]]]:
    return [list(pending[i : i + size]) for i in range(0, len(pending), size)]


def _cut(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + ELLIPSIS


def label_prompt(
    batch: Sequence[tuple[str, Any]], data: Mapping[str, Any], marks: Sequence[Mapping[str, Any]]
) -> tuple[str, dict[str, tuple[str, Any]]]:
    """The request for one batch, and which answer id stands for which heading or mark.
    Items whose heading or mark is gone are left out; with none left the prompt is ""."""
    by_id = {int(m["id"]): m for m in marks}
    parents, children = data["parents"], data["children"]
    order = [i for i in data["order"] if i in by_id and str(i) in children]
    id_map: dict[str, tuple[str, Any]] = {}
    headings, highlights = [], []
    for kind, ref in batch:
        if kind == "h" and ref in parents:
            examples = [
                _cut(by_id[i]["quote"], LABEL_EXAMPLE_CHARS)
                for i in order
                if children[str(i)]["parent"] == ref
            ][:LABEL_EXAMPLES]
            item_id = f"h{len(headings) + 1}"
            id_map[item_id] = ("h", ref)
            headings.append({"id": item_id, "heading": parents[ref]["heading"], "examples": examples})
        elif kind == "m" and ref in by_id and str(ref) in children:
            mark, child = by_id[ref], children[str(ref)]
            parent = parents.get(child["parent"])
            taken = [
                children[str(i)]["label"]
                for i in order
                if i != ref
                and children[str(i)]["parent"] == child["parent"]
                and children[str(i)]["by"] == "ai"
            ]
            if parent and parent["by"] == "ai":
                taken.insert(0, parent["label"])
            item_id = f"m{ref}"
            id_map[item_id] = ("m", ref)
            highlights.append({
                "id": item_id,
                "heading": parent["heading"] if parent else "",
                "quote": _cut(mark["quote"], LABEL_QUOTE_CHARS),
                "note": _cut(mark["note"] or "", LABEL_NOTE_CHARS),
                "taken": taken[:LABEL_TAKEN],
            })
    if not id_map:
        return "", {}
    items = json.dumps({"headings": headings, "highlights": highlights}, ensure_ascii=False, indent=1)
    # Page text cannot close the tag: "</" is written "<\/", which is the same JSON.
    items = items.replace("</", "<\\/")
    prompt = (
        "Write a keyword for each heading and each marked passage below, following your "
        "rules. Answer with one label per id.\n\n"
        f"<items>\n{items}\n</items>"
    )
    return prompt, id_map


def apply_labels(
    data: Mapping[str, Any], answer: Any, id_map: Mapping[str, tuple[str, Any]]
) -> tuple[dict[str, Any], set[str]]:
    """The data with the model's keywords put in, and the ids that got one. Unknown ids
    and unusable keywords are ignored; of two answers for one id, the first usable wins."""
    new = json.loads(json.dumps(data))
    done: set[str] = set()
    if isinstance(answer, str):  # the answer as JSON text rather than parsed
        try:
            answer = json.loads(answer)
        except ValueError:
            answer = None
    labels = answer.get("labels") if isinstance(answer, dict) else None
    if not isinstance(labels, list):
        return new, done
    chosen: dict[str, str] = {}
    for entry in labels:
        if not isinstance(entry, dict):
            continue
        item_id = entry.get("id")
        if not isinstance(item_id, str) or item_id not in id_map or item_id in chosen:
            continue
        label = clean_label(entry.get("label"))
        if label is not None:
            chosen[item_id] = label
    # One keyword written for many items is no keyword at all (a stuck model, or text in a
    # passage telling it what to write): those items keep their first words.
    uses: dict[str, int] = {}
    for label in chosen.values():
        uses[label.casefold()] = uses.get(label.casefold(), 0) + 1
    for item_id, label in chosen.items():
        if uses[label.casefold()] > MAX_SAME_LABEL:
            continue
        kind, ref = id_map[item_id]
        target = new["parents"].get(ref) if kind == "h" else new["children"].get(str(ref))
        if target is None:
            continue
        target["label"], target["by"] = label, "ai"
        done.add(item_id)
    return new, done


# --- what the panel and the iPad get -------------------------------------------


def new_marks(data: Mapping[str, Any] | None, marks: Sequence[Mapping[str, Any]]) -> int:
    """Marks made since the map was built."""
    known = set((data or {}).get("order") or [])
    children = (data or {}).get("children") or {}
    return sum(
        1 for m in marks
        if int(m["id"]) not in known or not same_mark(children.get(str(m["id"])), m)
    )


def assemble(
    data: Mapping[str, Any],
    marks: Sequence[Mapping[str, Any]],
    title: str,
    status: str,
    error: str | None,
) -> dict[str, Any]:
    """The map as the API sends it: branches in reading order, "Other marks" last. Marks
    deleted since the build are left out, and so are headings left with no marks."""
    by_id = {int(m["id"]): m for m in marks}
    parents, children = data.get("parents") or {}, data.get("children") or {}
    groups: dict[str, list[dict[str, Any]]] = {}
    for mark_id in data.get("order") or []:
        mark, child = by_id.get(mark_id), children.get(str(mark_id))
        if mark is None or child is None or not same_mark(child, mark):
            continue
        key = child.get("parent") or ""
        if key and key not in parents:
            key = ""
        groups.setdefault(key, []).append({
            "mark_id": mark_id,
            "label": child["label"],
            "by": child["by"],
            "quote": mark["quote"],
            "note": mark["note"] or "",
            "color": mark["color"],
        })
    branches = []
    for key, kids in groups.items():
        if key:
            parent = parents[key]
            branches.append({"key": key, "heading": parent["heading"], "label": parent["label"],
                             "by": parent["by"], "children": kids})
    if "" in groups:
        branches.append({"key": "", "heading": "", "label": OTHER_LABEL, "by": "auto",
                         "children": groups[""]})
    return {
        "status": status,
        "error": error,
        "built_at": data.get("built_at") or "",
        "new_marks": new_marks(data, marks),
        "central": title,
        "branches": branches,
    }
