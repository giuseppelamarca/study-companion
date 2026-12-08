"""Checks on the extension's files that need no browser."""

import json
import re
from pathlib import Path

EXTENSION = Path(__file__).resolve().parent.parent / "extension"


def test_the_background_worker_carries_the_manifest_version():
    # The panel and the page scripts compare the two to notice a worker that Chrome kept
    # from an older version; a forgotten bump would make them call a current worker old.
    manifest = json.loads((EXTENSION / "manifest.json").read_text())
    worker = (EXTENSION / "background.js").read_text()
    [version] = re.findall(r'^const WORKER_VERSION = "([^"]+)";$', worker, flags=re.M)
    assert version == manifest["version"]
