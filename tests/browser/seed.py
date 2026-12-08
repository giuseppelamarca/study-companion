"""Seed the throwaway server of run.sh: the studied pages and their first marks."""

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
# "the leaf" appears three times; the anchor points at the second one (in #p2).
store.add_mark(conn, art, "text", "the leaf", {"prefix": "Water enters through the roots and climbs to ", "suffix": ", where it is split."}, "green", "Second occurrence")
store.add_mark(conn, art, "text", "This sentence was removed from the page.", {"prefix": "", "suffix": ""}, "blue", "")
store.add_mark(conn, late, "text", "arrives late", {"prefix": "This text ", "suffix": ", after"}, "pink", "")
print(art, late)
