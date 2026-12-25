"""The browser scripts are our own copies, at the versions that we state.

An audit reads ``package.json``.  If a served file is a different version from
the one that file names, the audit answers for a script that nobody loads.
"""

import json
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.staticfiles.storage import ManifestStaticFilesStorage
from django.core.files.storage import FileSystemStorage

ROOT = Path(settings.BASE_DIR)
VENDOR = ROOT / "static" / "vendor"
VERSIONS: dict[str, str] = json.loads((ROOT / "package.json").read_text("utf-8"))["dependencies"]

SERVED_FILES = {
    "alpinejs": ["alpinejs/alpine.min.js"],
    "htmx.org": ["htmx/htmx.min.js"],
    "katex": ["katex/katex.min.js"],
    "pdfjs-dist": [
        f"pdfjs-{VERSIONS['pdfjs-dist']}/pdf.min.mjs",
        f"pdfjs-{VERSIONS['pdfjs-dist']}/pdf.worker.min.mjs",
    ],
}

# Cloudflare changes these two itself, so a copy of one stops working.
REMOTE_SCRIPTS = {
    "https://challenges.cloudflare.com/turnstile/v0/api.js",
    "https://static.cloudflareinsights.com/beacon.min.js",
}

SCRIPT_SRC = re.compile(r"""<script\b[^>]*?\bsrc=["']((?:https?:)?//[^"']+)""", re.IGNORECASE)
MODULE_URL = re.compile(r"""["'](https?://[^"']+\.m?js)["']""")


def test_every_listed_script_has_a_served_file() -> None:
    assert VERSIONS.keys() == SERVED_FILES.keys()


@pytest.mark.parametrize("package", sorted(SERVED_FILES))
def test_served_file_is_the_listed_version(package: str) -> None:
    quoted_version = re.compile(rf"""["'`]{re.escape(VERSIONS[package])}["'`]""")
    for name in SERVED_FILES[package]:
        assert quoted_version.search((VENDOR / name).read_text("utf-8")), name


def test_no_template_loads_a_script_from_another_host() -> None:
    found = {
        url
        for template in (ROOT / "templates").rglob("*.html")
        for url in SCRIPT_SRC.findall(template.read_text("utf-8"))
    }
    assert found == REMOTE_SCRIPTS


def test_our_scripts_import_nothing_from_another_host() -> None:
    sources = [*(ROOT / "static" / "js").glob("*.*js"), *(ROOT / "templates").rglob("*.html")]
    found = {url for path in sources for url in MODULE_URL.findall(path.read_text("utf-8"))}
    assert found <= REMOTE_SCRIPTS


def test_the_production_storage_accepts_the_copies(tmp_path: Path) -> None:
    """``collectstatic`` stops when a stylesheet names a file that we did not copy."""
    storage = ManifestStaticFilesStorage(location=str(tmp_path), base_url="/static/")
    source = FileSystemStorage(location=str(ROOT / "static"))
    paths: dict[str, tuple[FileSystemStorage, str]] = {}
    for path in VENDOR.rglob("*"):
        if path.is_file():
            name = path.relative_to(ROOT / "static").as_posix()
            with path.open("rb") as handle:
                storage.save(name, handle)
            paths[name] = (source, name)

    results = list(storage.post_process(paths))

    assert [result for result in results if isinstance(result[2], Exception)] == []


def test_pdf_viewer_finds_its_copy_of_pdfjs() -> None:
    viewer = ROOT / "static" / "js" / "pdf-viewer.mjs"
    names = re.findall(r"'(\.\./vendor/[^']+)'", viewer.read_text("utf-8"))
    assert len(names) == 2
    for name in names:
        assert (viewer.parent / name).is_file(), name
