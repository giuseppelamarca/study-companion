"""The study page for the iPad: its two pages, the extension files it is served, and the
upload path it uses. The page's own behaviour is checked in a browser by tests/web/."""

from __future__ import annotations

import os
import re
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from companion import web
from companion.web import (
    EXTENSION_DIRS,
    EXTENSION_FILES,
    PAGE_CSP,
    STATIC_FILES,
    STUDY_CSP,
    STUDY_FILES,
    WORKER_CSP,
    create_app,
    extension_file,
)

from test_copy import PDF
from test_study import BROWSER, FakeAgent, wait_ready

ROOT = Path(__file__).resolve().parent.parent
EXTENSION = ROOT / "extension"
STATIC = ROOT / "src" / "companion" / "static"
TOKEN = "s3cret-token"
PAGES = ("/study", "/study/copy.html")


@pytest.fixture
def open_settings(settings):
    return replace(settings, extension_dir=EXTENSION)


@pytest.fixture
def guarded(open_settings):
    return replace(open_settings, access_token=TOKEN)


def client_for(settings, **kwargs):
    return TestClient(create_app(settings, FakeAgent()), follow_redirects=False, **kwargs)


def sign_in(client):
    assert client.post("/api/login", json={"token": TOKEN}, headers=BROWSER).status_code == 204


def assert_page_headers(response, csp=STUDY_CSP):
    assert response.headers["content-security-policy"] == csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-cache"


# ---------- the two pages ----------


def test_pages_need_sign_in_when_a_token_is_set(guarded):
    with client_for(guarded) as client:
        for path in PAGES:
            response = client.get(path, params={"session": "0" * 32})
            assert response.status_code == 303 and response.headers["location"] == "/login"
        sign_in(client)
        study = client.get("/study", params={"session": "0" * 32})
        assert study.status_code == 200 and 'id="sessions"' in study.text
        assert study.headers["content-type"] == "text/html; charset=utf-8"
        assert_page_headers(study)
        viewer = client.get("/study/copy.html", params={"session": "0" * 32})
        assert viewer.status_code == 200 and 'id="pages"' in viewer.text
        assert_page_headers(viewer)


def test_pages_open_without_a_token(open_settings):
    with client_for(open_settings) as client:
        for path in PAGES:
            response = client.get(path)
            assert response.status_code == 200
            assert_page_headers(response)


def test_a_wrong_cookie_is_sent_to_login(guarded):
    with client_for(guarded, cookies={"companion_token": "wrong"}) as client:
        for path in PAGES:
            assert client.get(path).headers["location"] == "/login"


def test_the_words_page_keeps_its_policy_and_links_here(guarded):
    with client_for(guarded) as client:
        sign_in(client)
        words = client.get("/")
        assert words.headers["content-security-policy"] == PAGE_CSP
        assert 'href="/study"' in words.text
        assert client.get("/static/words.css").headers["content-security-policy"] == PAGE_CSP
        assert client.get("/login").status_code == 200  # still there with a token


def test_pages_are_only_served_through_their_routes(open_settings):
    with client_for(open_settings) as client:
        for name in ("study.html", "study-copy.html"):
            assert client.get(f"/study/{name}").status_code == 404
            assert client.get(f"/static/{name}").status_code == 404


# ---------- the page's own files and the extension's ----------


def test_the_page_files_are_served(open_settings):
    with client_for(open_settings) as client:
        for name, media_type in STUDY_FILES.items():
            if name.endswith(".html"):
                continue
            response = client.get(f"/study/{name}")
            assert response.status_code == 200, name
            assert response.headers["content-type"] == media_type
            assert response.content == (STATIC / name).read_bytes()
            assert_page_headers(response)
        # The study files are not words-page files, and the other way round.
        assert client.get("/static/study.js").status_code == 404
        assert client.get("/study/words.js").status_code == 404


def test_every_listed_extension_file_is_served_as_it_is(open_settings):
    with client_for(open_settings) as client:
        for path, media_type in EXTENSION_FILES.items():
            response = client.get(f"/study/{path}")
            assert response.status_code == 200, path
            assert response.headers["content-type"] == media_type, path
            assert response.content == (EXTENSION / path).read_bytes(), path
            csp = WORKER_CSP if path == "vendor/pdfjs/pdf.worker.min.mjs" else STUDY_CSP
            assert_page_headers(response, csp)
            assert response.headers["etag"] and response.headers["last-modified"]


def test_cmaps_and_standard_fonts_are_served(open_settings):
    with client_for(open_settings) as client:
        for path, media_type in (
            ("vendor/pdfjs/cmaps/Adobe-Japan1-UCS2.bcmap", "application/octet-stream"),
            ("vendor/pdfjs/standard_fonts/FoxitSerif.pfb", "application/octet-stream"),
            ("vendor/pdfjs/standard_fonts/LiberationSans-Regular.ttf", "font/ttf"),
        ):
            response = client.get(f"/study/{path}")
            assert response.status_code == 200, path
            assert response.headers["content-type"] == media_type
            assert response.content == (EXTENSION / path).read_bytes()
            assert_page_headers(response)


def test_every_shipped_cmap_and_font_fits_its_pattern():
    for folder, (pattern, types) in EXTENSION_DIRS.items():
        names = [p.name for p in (EXTENSION / folder).iterdir() if not p.name.startswith("LICENSE")]
        assert names, folder
        for name in names:
            assert pattern.fullmatch(name), name
            assert Path(name).suffix in types


def test_large_files_are_compressed(open_settings):
    with client_for(open_settings) as client:
        response = client.get("/study/vendor/pdfjs/pdf.min.mjs", headers={"Accept-Encoding": "gzip"})
        assert response.headers["content-encoding"] == "gzip"
        assert response.content == (EXTENSION / "vendor/pdfjs/pdf.min.mjs").read_bytes()


def fake_extension(tmp_path):
    folder = tmp_path / "ext"
    (folder / "vendor/pdfjs/cmaps").mkdir(parents=True)
    (folder / "manifest.json").write_text("{}")
    (folder / "copy.js").write_text("// one\n")
    return folder


def test_an_updated_file_gets_through(open_settings, tmp_path):
    folder = fake_extension(tmp_path)
    with client_for(replace(open_settings, extension_dir=folder)) as client:
        first = client.get("/study/copy.js")
        etag = first.headers["etag"]
        again = client.get("/study/copy.js", headers={"If-None-Match": etag})
        assert again.status_code == 304 and again.content == b""
        assert again.headers["etag"] == etag
        assert again.headers["content-security-policy"] == STUDY_CSP
        (folder / "copy.js").write_text("// two, longer\n")
        os.utime(folder / "copy.js", (1, 1))  # a different time as well as a different size
        changed = client.get("/study/copy.js", headers={"If-None-Match": etag})
        assert changed.status_code == 200 and changed.text == "// two, longer\n"
        assert changed.headers["etag"] != etag


# ---------- what is refused ----------

REFUSED = [
    "/study/../src/companion/web.py",
    "/study/%2e%2e/manifest.json",
    "/study/%2E%2E/%2E%2E/src/companion/web.py",
    "/study/vendor/pdfjs/cmaps/../../../manifest.json",
    "/study/vendor/pdfjs/cmaps/%2e%2e%2f%2e%2e%2fLICENSE",
    "/study/vendor/pdfjs/cmaps/%2e%2e/LICENSE",
    "/study/vendor%2fpdfjs%2fLICENSE",
    "/study/manifest.json",
    "/study/panel.js",
    "/study/panel.html",
    "/study/panel.css",
    "/study/copy.html.bak",
    "/study/mindmap.html",
    "/study/mindmap-page.js",
    "/study/icons/icon48.png",
    "/study/vendor/pdfjs/README.md",
    "/study/vendor/pdfjs/LICENSE",
    "/study/vendor/pdfjs/cmaps/.hidden.bcmap",
    "/study/vendor/pdfjs/cmaps/LICENSE",
    "/study/vendor/pdfjs/standard_fonts/LICENSE_FOXIT",
    "/study/vendor/pdfjs/standard_fonts/FoxitSerif.pfb.txt",
    "/study/vendor/pdfjs/cmaps/sub/78-H.bcmap",
    "/study//etc/passwd",
    "/study/%2fetc%2fpasswd",
    "/study/study.html",
    "/study/study-copy.html",
    "/study/..%5c..%5cweb.py",
    "/study/vendor%5cpdfjs%5cpdf.min.mjs",
    "/study/copy.js%00",
    "/study/copy.js%00.png",
    "/study/vendor/pdfjs/cmaps/78-H.bcmap%00",
    "/study/COPY.JS",
    "/study/Ink.js",
    "/study/vendor/pdfjs/Cmaps/78-H.bcmap",
    "/study/vendor/pdfjs/standard_fonts/FoxitSans.PFB",
    "/study/vendor/pdfjs/cmaps/%C4%B0.bcmap",
    "/study/vendor/pdfjs/cmaps/%EF%BC%A1.bcmap",
    "/study/vendor/pdfjs/cmaps/" + "a" * 81 + ".bcmap",
    "/study/vendor/pdfjs/cmaps/" + "a" * 5000 + ".bcmap",
    "/study/" + "a/" * 2000 + "ink.js",
    "/study/",
]


@pytest.mark.parametrize("path", REFUSED)
def test_anything_else_is_not_found(open_settings, path):
    with client_for(open_settings) as client:
        assert client.get(path).status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "..", "../manifest.json", "/etc/passwd", "vendor/pdfjs/cmaps/../../../web.py",
        "vendor/pdfjs/cmaps/..", "vendor/pdfjs/cmaps/.bcmap", "vendor/pdfjs/cmaps/a/b.bcmap",
        "vendor/pdfjs/cmaps/..\\..\\x.bcmap", "vendor\\pdfjs\\pdf.min.mjs", "copy.js\x00",
        "vendor/pdfjs/cmaps/x.bcmap\x00", "vendor/pdfjs/cmaps/x.bcmap\n", "./copy.js",
        "vendor/pdfjs/cmaps//x.bcmap", "vendor/pdfjs/standard_fonts/x.otf", "",
    ],
)
def test_the_lookup_refuses_odd_paths(path):
    assert extension_file(path) is None


def test_a_symlink_that_leads_out_is_refused(open_settings, tmp_path):
    folder = fake_extension(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("not for the page")
    (folder / "vendor/pdfjs/cmaps/x.bcmap").symlink_to(secret)
    (folder / "vendor/pdfjs/cmaps/y.bcmap").write_bytes(b"cmap")
    (folder / "ink.js").symlink_to(secret)
    with client_for(replace(open_settings, extension_dir=folder)) as client:
        assert client.get("/study/vendor/pdfjs/cmaps/x.bcmap").status_code == 404
        assert client.get("/study/ink.js").status_code == 404
        assert client.get("/study/vendor/pdfjs/cmaps/y.bcmap").content == b"cmap"
        assert client.get("/study/marks.js").status_code == 404  # listed, but not there


def test_a_listed_folder_that_is_a_symlink_out_is_refused(open_settings, tmp_path):
    folder = fake_extension(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "x.bcmap").write_bytes(b"not for the page")
    cmaps = folder / "vendor/pdfjs/cmaps"
    cmaps.rmdir()
    cmaps.symlink_to(elsewhere)
    with client_for(replace(open_settings, extension_dir=folder)) as client:
        assert client.get("/study/vendor/pdfjs/cmaps/x.bcmap").status_code == 404


def test_without_the_extension_folder_the_page_still_opens(open_settings, tmp_path, caplog):
    missing = replace(open_settings, extension_dir=tmp_path / "nothing")
    with client_for(missing) as client:
        assert "COMPANION_EXTENSION_DIR" in caplog.text
        assert client.get("/study").status_code == 200
        assert client.get("/study/copy.js").status_code == 404
        assert client.get("/study/vendor/pdfjs/cmaps/78-H.bcmap").status_code == 404
        assert client.get("/study/study.js").status_code == 200


def test_a_folder_without_a_manifest_does_not_count(open_settings, tmp_path):
    (tmp_path / "copy.js").write_text("// not the extension")
    assert web.extension_root(replace(open_settings, extension_dir=tmp_path)) is None


def test_the_checkout_extension_is_found_by_default(settings):
    assert settings.extension_dir is None
    assert web.extension_root(settings) == EXTENSION


def test_the_folder_comes_from_the_environment(monkeypatch):
    from companion.config import Settings

    monkeypatch.setenv("COMPANION_EXTENSION_DIR", "/app/extension")
    assert Settings.from_env().extension_dir == Path("/app/extension")
    monkeypatch.setenv("COMPANION_EXTENSION_DIR", "  ")
    assert Settings.from_env().extension_dir is None


# ---------- the lists and the files they name ----------


def test_the_lists_do_not_share_a_name_and_every_file_exists():
    assert not set(STUDY_FILES) & set(EXTENSION_FILES)
    assert not set(STUDY_FILES) & set(STATIC_FILES)
    for name in STUDY_FILES:
        assert (STATIC / name).is_file(), name
    for path in EXTENSION_FILES:
        assert (EXTENSION / path).is_file(), path
    for folder in EXTENSION_DIRS:
        assert (EXTENSION / folder).is_dir(), folder


def test_the_pages_load_only_what_is_served():
    for name in ("study.html", "study-copy.html"):
        html = (STATIC / name).read_text()
        for url in re.findall(r'(?:src|href)="(/study/[^"]*)"', html):
            path = url[len("/study/"):]
            assert path in STUDY_FILES or path in EXTENSION_FILES, (name, url)


def test_the_viewer_page_has_every_id_copy_js_uses():
    copy_js = (EXTENSION / "copy.js").read_text()
    html = (STATIC / "study-copy.html").read_text()
    ids = set(re.findall(r'\$\("([^"]+)"\)', copy_js))
    assert ids
    for element in ids:
        assert f'id="{element}"' in html, element


def chrome_members(source: str) -> set[str]:
    code = "\n".join(line for line in source.splitlines() if not line.strip().startswith("//"))
    found = set()
    for match in re.finditer(r"chrome\.(\w+)(?:\.(\w+))?(?:\.(\w+))?", code):
        found.add([name for name in match.groups() if name][-1])
    return found


def test_the_shim_covers_what_the_extension_files_use():
    shim = (STATIC / "study-shim.js").read_text()
    used = set()
    for name in ("background.js", "marks.js", "ink.js", "copy.js"):
        used |= chrome_members((EXTENSION / name).read_text())
    assert used
    missing = sorted(name for name in used if not re.search(rf"\b{name}\b", shim))
    assert not missing


# ---------- what the upload from the iPad uses ----------


def test_a_pdf_studied_from_the_page(guarded):
    with client_for(guarded) as client:
        sign_in(client)
        created = client.post(
            "/api/study/sessions",
            json={"title": "Notes", "url": "upload:notes.pdf", "text": "Plants make sugar."},
            headers=BROWSER,
        )
        assert created.status_code == 202
        session_id = created.json()["id"]
        assert created.json()["url"] == "upload:notes.pdf"
        wait_ready(client, session_id)
        copy_url = f"/api/study/sessions/{session_id}/copy"
        refused = client.put(copy_url, params={"kind": "pdf"}, content=PDF,
                             headers={"Content-Type": "application/pdf"})
        assert refused.status_code == 403
        saved = client.put(copy_url, params={"kind": "pdf"}, content=PDF,
                           headers={"Content-Type": "application/pdf"} | BROWSER)
        assert saved.status_code == 200 and saved.json()["copy"]["kind"] == "pdf"
        listed = client.get("/api/study/sessions").json()
        assert [s["copy"]["kind"] for s in listed if s["id"] == session_id] == ["pdf"]
        assert client.get(copy_url).content == PDF


def test_the_image_carries_the_extension():
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "COPY extension ./extension" in dockerfile
    assert "ENV COMPANION_EXTENSION_DIR=/app/extension" in dockerfile
    ignored = (ROOT / ".dockerignore").read_text().split()
    assert "extension" not in ignored and "extension/" not in ignored
