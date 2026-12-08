"""Start the throwaway server of the browser checks with a fake model for the mind map's
keywords, so they are known in advance and no key or plan is needed. Only the keyword
request is replaced (SdkStudyAgent.label); the rest of the server runs as it is.

The fake's keywords: a heading's is the part before its colon, in lower case ("Image token
cost: Calculate before you commit" -> "image token cost"); a passage's is its first three
words of more than three letters, in lower case. Each request is written to $FAKE_MODEL_LOG,
one JSON line with the headings and mark ids it asked about, so a check can tell what was
asked again. A passage holding FAIL-KEYWORDS makes the request fail, as a model that cannot
be reached would.

Used by tests/browser/run.sh and tests/web/run.sh: python fake_model.py serve
"""

import asyncio
import json
import os
import re
import sys

from companion.cli import main
from companion.study import agent

LOG = os.environ.get("FAKE_MODEL_LOG", "/tmp/fake-model.jsonl")
DELAY = float(os.environ.get("FAKE_MODEL_DELAY", "1.0"))  # long enough to see "Writing keywords…"


def heading_label(text: str) -> str:
    return re.split(r": | – | — | - ", text, maxsplit=1)[0].strip().lower()


def quote_label(text: str) -> str:
    words = [w for w in re.findall(r"[^\W_]+", text) if len(w) > 3]
    return " ".join(words[:3]).lower() or "passage"


async def label(self, prompt, *, schema, model, effort):
    items = json.loads(prompt.split("<items>", 1)[1].rsplit("</items>", 1)[0])
    labels = [{"id": h["id"], "label": heading_label(h["heading"])} for h in items["headings"]]
    labels += [{"id": m["id"], "label": quote_label(m["quote"])} for m in items["highlights"]]
    with open(LOG, "a", encoding="utf-8") as log:
        asked = {"headings": [h["heading"] for h in items["headings"]], "marks": [int(m["id"][1:]) for m in items["highlights"]]}
        log.write(json.dumps({**asked, "model": model, "effort": effort}) + "\n")
    await asyncio.sleep(DELAY)
    if any("FAIL-KEYWORDS" in m["quote"] for m in items["highlights"]):
        raise agent.AgentError("The model could not be reached.")  # a check of the error shown
    return agent.LabelResult(data={"labels": labels}, cost_usd=0.0, model=model)


agent.SdkStudyAgent.label = label

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
