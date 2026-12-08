"""Seed the throwaway server of run.sh: the studied pages and their first marks."""

import json

from companion import db
from companion.study import store

conn = db.connect("/data/companion.db")
base = "http://scm-pages:8000/"
art = store.create_session(conn, "Photosynthesis", base + "article.html", 100)
late = store.create_session(conn, "Late page", base + "late.html", 100)
pen = store.create_session(conn, "Pen edge cases", base + "pen.html", 100)
tall = store.create_session(conn, "A very long page", base + "tall.html", 100)
# One page with two sessions: the newer one is first in the list of studied addresses.
older = store.create_session(conn, "Older visit", base + "twice.html", 100)
newer = store.create_session(conn, "Newer visit", base + "twice.html", 100)
for sid in (art, late, pen, tall, older, newer):
    store.update_session(conn, sid, status="ready")
# Pages whose text scrolls inside boxes and frames: their copies must hold all of it.
whole = {}
for title, name in [("App shell", "shell.html"), ("Nested boxes", "nested.html"), ("Same-site frame", "frame-same.html"),
                    ("Other-site frame", "frame-cross.html"), ("Lazy pictures", "lazy.html"), ("Sticky header", "sticky.html"),
                    ("Responsive shell", "responsive.html"), ("Decorated page", "decor.html")]:
    whole[name] = store.create_session(conn, title, base + name, 100)
    store.update_session(conn, whole[name], status="ready")
store.add_mark(conn, whole["shell.html"], "text", "The shell lesson ends with this marker sentence.", {"prefix": "", "suffix": ""}, "yellow", "")
# "the leaf" appears three times; the anchor points at the second one (in #p2).
store.add_mark(conn, art, "text", "the leaf", {"prefix": "Water enters through the roots and climbs to ", "suffix": ", where it is split."}, "green", "Second occurrence")
store.add_mark(conn, art, "text", "This sentence was removed from the page.", {"prefix": "", "suffix": ""}, "blue", "")
store.add_mark(conn, late, "text", "arrives late", {"prefix": "This text ", "suffix": ", after"}, "pink", "")
# The mind map: a lesson like the one in his screenshot, with one mark saved before marks
# kept their heading (it gets one when the map is made with the page open); a page with
# every kind of heading; and a session with no marks at all.
lesson = store.create_session(conn, "Vision lesson", base + "lesson.html", 100)
kinds = store.create_session(conn, "Heading kinds", base + "headings.html", 100)
for sid in (lesson, kinds):
    store.update_session(conn, sid, status="ready")
store.add_message(conn, lesson, "assistant", "overview", "A lesson about **pictures**.")
store.add_mark(conn, lesson, "text", "The Files API uploads a picture once",
               {"prefix": "keeps the request small when the file is online. ", "suffix": " and reuses it across requests."}, "blue", "")
# Headings on a page like the documentation of his screenshot (tabs, a sidebar, cards, a
# hidden screen, frames), and on a page with no headings at all.
docs = store.create_session(conn, "Vision docs", base + "docs.html", 100)
bare = store.create_session(conn, "No headings", base + "noheadings.html", 100)
# A big map: 12 headings with 15 passages each, one passage of 5000 characters, markup in a
# heading and in a passage (shown as text, never run), and a passage with no heading. Its
# page is not open, so nothing is found there.
big = store.create_session(conn, "Big map: twelve headings of a long course that goes on and on about pictures", base + "bigmap.html", 100)
for sid in (docs, bare, big):
    store.update_session(conn, sid, status="ready")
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
# An older map, drawn by the model from the conversation: it still opens.
store.add_message(conn, kinds, "assistant", "overview", "Headings of every kind.")
store.add_message(conn, kinds, "user", "mindmap", "Mind map")
store.add_message(conn, kinds, "assistant", "mindmap", json.dumps({
    "central": "Older map", "branches": [{"label": "Drawn by the model", "children": [{"label": "From the talk", "note": "an older note"}]}],
}))
print(art, late)
