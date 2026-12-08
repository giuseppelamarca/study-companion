"""Seed the throwaway server of tests/web/run.sh: a session whose saved copy is a PDF, with
a text mark and a stroke on it and a conversation with a mind map, one with no copy, and
one with a big map of marks."""

import json
import shutil
from pathlib import Path

from companion import db
from companion.study import store

conn = db.connect("/data/companion.db")
copies = Path("/data/copies")
copies.mkdir(parents=True, exist_ok=True)

pdf = store.create_session(conn, "Cell biology notes", "upload:notes.pdf", 100)
shutil.copyfile("/check-pages/notes.pdf", copies / f"{pdf}.pdf")
store.set_copy(conn, pdf, "pdf", (copies / f"{pdf}.pdf").stat().st_size)
store.add_message(
    conn, pdf, "assistant", "overview",
    "## Overview\n\nThe **mitochondria** turn glucose into *ATP*.\n\n- Ribosomes build proteins\n- The nucleus keeps the DNA",
    "claude-opus-5-5", "high",
)
store.add_message(conn, pdf, "user", "mindmap", "Mind map")
store.add_message(conn, pdf, "assistant", "mindmap", json.dumps({
    "central": "The cell",
    "branches": [
        {"label": "Energy", "children": [{"label": "Mitochondria", "note": "make ATP"}]},
        {"label": "Proteins", "children": [{"label": "Ribosomes"}]},
    ],
}))
store.update_session(conn, pdf, status="ready")
# Marked under the PDF's large "Cell energy" line, which is kept as its heading (for the mind map).
store.add_mark(conn, pdf, "text", "powerhouse of the cell",
               {"prefix": "Mitochondria are the ", "suffix": ".", "heading": {"text": "Cell energy", "level": 0}}, "green", "Seeded note")
store.add_mark(conn, pdf, "ink", "Page two", {
    "surface": "copy", "width": 2.5, "points": [0, 0, 0.5, 40, 12, 0.5, 80, 0, 0.5],
    "element": {"tag": "div", "path": "#page-2", "src": "", "index": 0, "dx": 70, "dy": 60, "w": 612},
    "doc": {"x": 100, "y": 900, "vw": 834},
}, "blue")

plain = store.create_session(conn, "A web page studied on the PC", "https://example.org/article", 100)
store.add_message(conn, plain, "assistant", "overview", "A page about **leaves**.")
store.update_session(conn, plain, status="ready")
# A big mind map: 12 headings with 15 passages each, one passage of 5000 characters, markup
# in a heading and a passage (shown as text, never run), one passage with no heading. Its
# PDF was not kept, so there is no copy to go to.
big = store.create_session(conn, "Big map of a long course", "upload:big-course.pdf", 100)
store.add_message(conn, big, "assistant", "overview", "A long course.")
store.update_session(conn, big, status="ready")
colors = ["yellow", "green", "blue", "pink"]
for h in range(1, 13):
    heading = f"Topic {h}: what part {h} of the course is about"
    if h == 12:
        heading = "<b>Bold</b> & <script>alert(2)</script>: markup in a heading"
    for c in range(1, 16):
        store.add_mark(conn, big, "text", f"Passage {h}.{c} explains one point of topic {h} in a few plain words.",
                       {"prefix": "", "suffix": "", "heading": {"text": heading, "level": 2}}, colors[(h + c) % 4],
                       "A note of mine" if c == 1 else "")
    if h == 1:
        store.add_mark(conn, big, "text", "Unbroken" + "x" * 300 + " " + " ".join(["long"] * 938),
                       {"prefix": "", "suffix": "", "heading": {"text": heading, "level": 2}}, "pink", "n" * 3000)
store.add_mark(conn, big, "text", "<img src=x onerror=alert(1)>", {"prefix": "", "suffix": ""}, "yellow", "<i>note</i>")
print(pdf, plain)
