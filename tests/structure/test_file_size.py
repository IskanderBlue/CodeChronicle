"""Every hand-written Python module stays at or under 800 physical lines.

Large modules accumulate unrelated responsibilities and turn every feature into a
merge-conflict magnet.  The ceiling is enforced here rather than left to review
memory.

When a module reaches 800 lines, split it along a real domain seam — do not
shave blank lines, shorten docstrings, or move a single trivial helper just to
sneak back under the limit.

Exemptions are strictly structural:
- ``migrations/`` (Django-generated schema history).
- ``data/keywords.py`` (generated static CCM vocabulary table; other modules in
  ``data/`` carry executable logic and are NOT exempt).
"""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Directories governed by the ceiling: all eight app packages, the Django
#: project package, and operational scripts.
GOVERNED_DIRS = (
    "shared",
    "data",
    "core",
    "accounts",
    "telemetry",
    "corpus",
    "search",
    "web",
    "code_chronicle",
    "scripts",
)

#: Generated static data tables (not hand-written logic) exempt from the cap.
EXEMPT_FILES = frozenset({
    "data/keywords.py",
})

#: Hard ceiling in physical lines (``len(text.splitlines())``).
MAX_LINES = 800


def _governed_python_files() -> list[Path]:
    files: list[Path] = []
    for dirname in GOVERNED_DIRS:
        root = REPO_ROOT / dirname
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            if "migrations" in path.parts:
                continue
            rel = path.relative_to(REPO_ROOT).as_posix()
            if rel in EXEMPT_FILES:
                continue
            files.append(path)
    return files


def test_no_module_exceeds_800_lines() -> None:
    """Every governed Python module must be <= MAX_LINES physical lines."""
    offenders: list[str] = []
    for path in _governed_python_files():
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        if line_count > MAX_LINES:
            rel = path.relative_to(REPO_ROOT).as_posix()
            offenders.append(f"  {rel}: {line_count} lines (limit {MAX_LINES})")

    assert not offenders, (
        "Python modules exceeding the 800-line ceiling. Split along real domain "
        "seams rather than shaving lines or moving trivia:\n" + "\n".join(offenders)
    )


def test_exempt_files_exist() -> None:
    """Every path in EXEMPT_FILES must still exist (no stale exemptions)."""
    missing = [rel for rel in sorted(EXEMPT_FILES) if not (REPO_ROOT / rel).is_file()]
    assert not missing, f"Stale entries in EXEMPT_FILES: {missing}"
