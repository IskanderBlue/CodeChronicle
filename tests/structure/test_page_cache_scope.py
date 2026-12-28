"""A deploy names the cached pages that it can change (``scripts/page_cache_scope.py``)."""

import re
from pathlib import Path

import pytest
import yaml

from scripts import page_cache_scope
from scripts.page_cache_scope import ROOT, RULES, deploy_scope, scope_of

OLD = "a" * 40
NEW = "b" * 40


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (["templates/landing.html"], "/,/about/"),
        (["templates/landing.html", "tests/web/test_landing.py"], "/,/about/"),
        (["web/views/landing.py"], "/,/about/,/permit-transition-ontario/"),
        (["templates/compare.html", "templates/guard_height.html"],
         "/compare/*,/guard-height-ontario/"),
        (["README.md", "templates/account/login.html"], "none"),
        ([], "none"),
        # Shared by every page.
        (["templates/base.html"], "all"),
        (["templates/landing.html", "templates/partials/_provenance_band.html"], "all"),
        (["static/css/input.css"], "all"),
        (["core/migrations/0099_new.py"], "all"),
        # No rule.
        (["web/views/something_new.py"], "all"),
    ],
)
def test_scope_of_changed_files(files: list[str], expected: str) -> None:
    assert scope_of(files) == expected


def test_each_rule_names_a_file_that_exists() -> None:
    """A rule for a moved file is dead, and the new file then means ``all``."""
    missing = [glob for glob, _ in RULES if not any(ROOT.glob(glob.replace("/*", "/**/*")))]
    assert missing == []


@pytest.mark.parametrize("name", ["guard_height", "permit_transition", "landing",
                                  "history", "insights", "teams"])
def test_a_view_with_a_rule_feeds_only_the_pages_in_its_rule(name: str) -> None:
    """Another view that imports one of these modules can also change."""
    allowed = {"landing": {"permit_transition.py"}}.get(name, set())
    importers = {
        path.name
        for path in Path(ROOT / "web").rglob("*.py")
        if path.name != "__init__.py"
        and re.search(rf"web\.views\.{name} import", path.read_text("utf-8"))
    }
    assert importers == allowed


def test_the_comparison_starts_at_the_running_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str]] = []

    def fake(live: str, new: str) -> list[str]:
        seen.append((live, new))
        return ["templates/landing.html"]

    monkeypatch.setattr(page_cache_scope, "changed_files", fake)
    assert deploy_scope(f"{OLD}\n", NEW) == "/,/about/"
    assert seen == [(OLD, NEW)]


@pytest.mark.parametrize(
    ("live", "new"),
    [("", NEW), ("latest", NEW), (OLD, "latest"),
     # Two commits that git does not have.
     (OLD, NEW)],
)
def test_an_unknown_commit_means_all(live: str, new: str) -> None:
    assert deploy_scope(live, new) == "all"


def test_the_workflow_finds_the_scope_before_it_replaces_the_image() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/publish.yml").read_text("utf-8"))
    steps = {s["name"]: s for s in workflow["jobs"]["deploy-production"]["steps"]}
    names = list(steps)
    assert names.index("Find the cached pages to replace") < names.index(
        "Deploy application container"
    )
    assert "'${PAGE_SCOPE}'" in steps["Deploy application container"]["run"]
    # The image name is ``latest`` after a restart of the VM, so it is no source.
    find = steps["Find the cached pages to replace"]["run"]
    assert "RELEASE_SHA" in find
    assert ".Config.Image" not in find
    assert "RELEASE_SHA=${RELEASE_SHA}" in (ROOT / "Dockerfile").read_text("utf-8")
    # git diff needs the commit of the running image.
    assert steps["Check out repository"]["with"]["fetch-depth"] == 0
