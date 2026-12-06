"""Mind maps: the agent turns a study session into a tree, which the extension draws.

The agent answers in text, so the tree comes back as JSON inside its answer. It is parsed,
checked against the shape below, trimmed to a size that still reads well, and the small
branch icons (SVG written by the model) are cleaned like the Polish pictures. What is
stored is canonical JSON, so the extension never has to trust the model's raw output.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..polish.svgsafe import UnsafeSvg, sanitize

MAX_BRANCHES = 8
MAX_CHILDREN = 6
MAX_DEPTH = 3  # levels below the central topic
MAX_ICON_CHARS = 3000


class MindMapError(ValueError):
    pass


class Node(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    label: str = Field(min_length=1)
    note: str = ""
    icon: str = ""
    children: list["Node"] = Field(default_factory=list)

    @field_validator("label")
    @classmethod
    def _short_label(cls, value: str) -> str:
        return value[:60]

    @field_validator("note")
    @classmethod
    def _short_note(cls, value: str) -> str:
        return value[:300]


class MindMap(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    central: str = Field(min_length=1)
    branches: list[Node] = Field(min_length=1)

    @field_validator("central")
    @classmethod
    def _short_central(cls, value: str) -> str:
        return value[:80]


def prompt(updating: bool) -> str:
    action = (
        "Update the mind map so that it covers everything in this session so far, including "
        "any parts added since the last map. Keep the previous structure where it still fits."
        if updating
        else "Turn everything in this session so far (all parts of the material, your "
        "summaries and my questions) into a mind map I can revise from."
    )
    return f"""{action}

Answer with only a JSON object in a ```json code block, nothing before or after it:

{{
  "central": "the topic, 1 to 4 words",
  "branches": [
    {{
      "label": "main idea, 1 to 4 words",
      "note": "one short sentence that explains it",
      "icon": "<svg xmlns=\\"http://www.w3.org/2000/svg\\" viewBox=\\"0 0 24 24\\">...</svg>",
      "children": [
        {{"label": "keyword", "note": "one short sentence", "children": [
          {{"label": "detail keyword", "note": ""}}
        ]}}
      ]
    }}
  ]
}}

Rules:
- 4 to 7 main branches for the main ideas, in a logical order (the order of the material,
  or cause before effect).
- Each main branch has 2 to 5 children; a child may have up to 4 children of its own. No
  deeper than that.
- Labels are keywords, 1 to 4 words, never sentences. The explanation goes in "note".
- Only what the material says or what we discussed; nothing invented.
- "icon" only on main branches: a simple pictogram of the idea, as an SVG with viewBox
  0 0 24 24, one to four shapes, white strokes (stroke="#ffffff", stroke-width="2",
  fill="none", round caps and joins), no text, no colours, no scripts or links.
- Write labels and notes in the language of your summaries."""


def _extract_json(text: str) -> Any:
    fenced = re.findall(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    candidates = fenced + [text]
    for candidate in candidates:
        start, end = candidate.find("{"), candidate.rfind("}")
        if start == -1 or end <= start:
            continue
        try:
            return json.loads(candidate[start : end + 1])
        except json.JSONDecodeError:
            continue
    raise MindMapError("The answer did not contain a JSON mind map.")


def _trim(node: Node, depth: int) -> dict[str, Any]:
    data: dict[str, Any] = {"label": node.label}
    if node.note:
        data["note"] = node.note
    if depth == 1 and node.icon and len(node.icon) <= MAX_ICON_CHARS:
        try:
            data["icon"] = sanitize(node.icon)
        except UnsafeSvg:
            pass  # a branch without its icon is still useful
    if depth < MAX_DEPTH and node.children:
        data["children"] = [_trim(child, depth + 1) for child in node.children[:MAX_CHILDREN]]
    return data


def parse(text: str) -> str:
    """Return the mind map as canonical JSON, or raise MindMapError."""
    try:
        tree = MindMap.model_validate(_extract_json(text))
    except ValidationError as exc:
        raise MindMapError(f"The mind map had the wrong shape: {exc.errors()[0]['msg']}") from exc
    data = {
        "central": tree.central,
        "branches": [_trim(branch, 1) for branch in tree.branches[:MAX_BRANCHES]],
    }
    return json.dumps(data, ensure_ascii=False)
