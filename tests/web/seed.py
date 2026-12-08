"""Seed the throwaway server of tests/web/run.sh: a session whose saved copy is a PDF, with
a text mark and a stroke on it and a conversation with a mind map, and one with no copy."""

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
store.add_mark(conn, pdf, "text", "powerhouse of the cell", {"prefix": "Mitochondria are the ", "suffix": "."}, "green", "Seeded note")
store.add_mark(conn, pdf, "ink", "Page two", {
    "surface": "copy", "width": 2.5, "points": [0, 0, 0.5, 40, 12, 0.5, 80, 0, 0.5],
    "element": {"tag": "div", "path": "#page-2", "src": "", "index": 0, "dx": 70, "dy": 60, "w": 612},
    "doc": {"x": 100, "y": 900, "vw": 834},
}, "blue")

plain = store.create_session(conn, "A web page studied on the PC", "https://example.org/article", 100)
store.add_message(conn, plain, "assistant", "overview", "A page about **leaves**.")
store.update_session(conn, plain, status="ready")
print(pdf, plain)
