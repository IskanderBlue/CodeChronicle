"""Say which cached pages a deploy must replace, from the files that it changes.

nginx on the VM keeps each anonymous page for 30 days.  The deploy sends this
answer to ``deploy-web.sh``, and a job on the VM replaces only those pages
(``modules/compute/refresh-pages.py`` in the Terraform repository).

The answer is ``all``, ``none``, or paths with commas.  A path that ends in
``*`` is a prefix.

**A file with no rule means ``all``.**  A missing rule then costs database time.
It does not leave an old page in front of a reader.  So add a rule only when you
know each page that the file can change, and look at who imports a module first:
``web/views/landing.py`` also feeds the permit-transition article.
"""

import argparse
import re
import subprocess
from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

NOTHING: tuple[str, ...] = ()
#: One view and one template serve both addresses.
LANDING = ("/", "/about/")

#: The first match wins.  ``*`` also matches a ``/``.
RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    # Not in the image.
    ("tests/*", NOTHING),
    ("docs/*", NOTHING),
    ("tasks/*", NOTHING),
    ("packages/*", NOTHING),
    (".github/*", NOTHING),
    ("*.md", NOTHING),
    ("conftest.py", NOTHING),
    ("requirements-dev.lock", NOTHING),
    ("scripts/page_cache_scope.py", NOTHING),
    # Pages that nginx does not keep.
    ("templates/account/*", NOTHING),
    ("templates/accept_terms.html", NOTHING),
    ("templates/compare_missing.html", NOTHING),
    ("templates/compare_print.html", NOTHING),
    ("templates/history.html", NOTHING),
    ("templates/insights.html", NOTHING),
    ("templates/pricing.html", NOTHING),
    ("templates/regulation/provision_print.html", NOTHING),
    ("templates/robots.txt", NOTHING),
    ("templates/search.html", NOTHING),
    ("templates/settings.html", NOTHING),
    ("templates/stripe_success.html", NOTHING),
    ("templates/team_invite.html", NOTHING),
    ("static/js/search.js", NOTHING),
    ("web/views/history.py", NOTHING),
    ("web/views/insights.py", NOTHING),
    ("web/views/teams.py", NOTHING),
    # One page, or one kind of page.
    ("templates/landing.html", LANDING),
    ("static/css/landing.css", LANDING),
    ("web/views/landing.py", (*LANDING, "/permit-transition-ontario/")),
    ("templates/guard_height.html", ("/guard-height-ontario/",)),
    ("web/views/guard_height.py", ("/guard-height-ontario/",)),
    ("templates/permit_transition.html", ("/permit-transition-ontario/",)),
    ("web/views/permit_transition.py", ("/permit-transition-ontario/",)),
    ("templates/data_sources.html", ("/sources/",)),
    ("templates/list_punctuation.html", ("/list-punctuation/",)),
    ("templates/privacy_policy.html", ("/privacy/",)),
    ("templates/terms_of_service.html", ("/terms/",)),
    ("templates/verification_guide.html", ("/verification-rail/",)),
    ("templates/compare.html", ("/compare/*",)),
    ("templates/regulation/chain.html", ("/edition/*",)),
    ("templates/regulation/edition_contents.html", ("/edition/*",)),
    ("templates/regulation/detail.html", ("/regulation/*",)),
    ("templates/regulation/provision_permalink.html", ("/provision/*",)),
)


def scope_of(files: Iterable[str]) -> str:
    """The pages that these changed files can change."""
    pages: set[str] = set()
    for file in files:
        rule = next((found for glob, found in RULES if fnmatchcase(file, glob)), None)
        if rule is None:
            return "all"
        pages.update(rule)
    return ",".join(sorted(pages)) or "none"


def changed_files(live: str, new: str) -> list[str] | None:
    """The files that differ between two commits, or None if git cannot say."""
    result = subprocess.run(
        # Without --no-renames, a renamed file shows only its new name.
        ["git", "diff", "--name-only", "--no-renames", "-z", live, new, "--"],
        cwd=ROOT, capture_output=True, check=False, encoding="utf-8",
    )
    if result.returncode != 0:
        return None
    return [name for name in result.stdout.split("\0") if name]


def deploy_scope(live_image: str, new: str) -> str:
    """The scope of a deploy over the image that runs on the VM now.

    The comparison starts at the running image and not at the previous commit,
    because a push can skip its deploy, and a deploy can fail.
    """
    live = live_image.strip().rpartition(":")[2]
    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (live, new)):
        return "all"
    files = changed_files(live, new)
    return "all" if files is None else scope_of(files)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-image", required=True, help="the image that runs on the VM")
    parser.add_argument("--new", required=True, help="the commit to deploy")
    args = parser.parse_args()
    print(deploy_scope(args.live_image, args.new))


if __name__ == "__main__":
    main()
