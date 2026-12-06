from __future__ import annotations

import json

import pytest

from companion.study import mindmap

ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8" stroke="#ffffff" fill="none"/></svg>'


def tree(branches=4, children=3, grandchildren=2):
    return {
        "central": "Managed Agents",
        "branches": [
            {
                "label": f"Idea {b}",
                "note": f"Why idea {b} matters.",
                "icon": ICON,
                "children": [
                    {
                        "label": f"Point {b}.{c}",
                        "note": "short",
                        "children": [{"label": f"Detail {b}.{c}.{g}", "children": [{"label": "too deep"}]} for g in range(grandchildren)],
                    }
                    for c in range(children)
                ],
            }
            for b in range(branches)
        ],
    }


def test_parse_fenced_json_and_keep_icons_clean():
    text = "Here you go:\n```json\n" + json.dumps(tree()) + "\n```\nEnjoy!"
    data = json.loads(mindmap.parse(text))
    assert data["central"] == "Managed Agents"
    first = data["branches"][0]
    assert first["icon"].startswith('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">')
    assert first["children"][0]["children"][0] == {"label": "Detail 0.0.0"}  # 3 levels, no deeper
    assert "icon" not in first["children"][0]  # icons only on main branches


def test_limits_and_unsafe_icons():
    big = tree(branches=12, children=9)
    big["branches"][0]["icon"] = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><script>alert(1)</script></svg>'
    big["branches"][1]["icon"] = "<svg><not closed"
    big["branches"][2]["label"] = "x" * 500
    data = json.loads(mindmap.parse(json.dumps(big)))
    assert len(data["branches"]) == mindmap.MAX_BRANCHES
    assert all(len(b["children"]) <= mindmap.MAX_CHILDREN for b in data["branches"])
    assert "alert" not in data["branches"][0]["icon"]
    assert "icon" not in data["branches"][1]  # unusable icon dropped, branch kept
    assert len(data["branches"][2]["label"]) == 60


@pytest.mark.parametrize(
    "text",
    [
        "Sorry, I cannot do that.",
        "```json\n{\"central\": \"x\"}\n```",  # no branches
        "```json\n{\"central\": \"\", \"branches\": [{\"label\": \"a\"}]}\n```",
        "{not json at all}",
    ],
)
def test_unusable_answers(text):
    with pytest.raises(mindmap.MindMapError):
        mindmap.parse(text)


def test_prompt_mentions_update_only_when_updating():
    assert "Update the mind map" in mindmap.prompt(True)
    assert "Turn everything" in mindmap.prompt(False)
