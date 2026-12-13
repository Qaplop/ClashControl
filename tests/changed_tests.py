"""Pick the test files that are relevant to a set of changed files (used by ``run_tests.ps1 -Changed``).

Why: the whole suite (4000+ tests) is the pre-deploy gate, but while iterating on a change only the
tests that can actually notice it are worth running. This is a deliberately simple, transparent
heuristic (no coverage database, nothing to go stale):

* a changed test file selects itself;
* a changed source module ``foo.py`` selects every test file that mentions ``foo`` as a whole word
  (imports, patch targets, source scans) - over-selection only costs seconds, under-selection is
  what the periodic full run is for;
* a changed ``translations/*.json`` selects every test file that mentions ``translations`` or ``i18n``;
* the *guard* tests (they scan or parse the whole source tree, e.g. "no raw SQL in the UI layer",
  command payload limits, translation key coverage) are ALWAYS included, because any edit can break
  them without touching their own imports;
* changes that can affect everything (conftest, builders, pyproject.toml, requirements*.txt,
  run_tests.ps1, this file) or a changed source file nothing mentions fall back to the FULL suite.

Run as ``python tests/changed_tests.py [--since REF]``: prints the selected test files separated by
spaces, or the single word ``ALL`` when the full suite should run. ``--explain`` prints why.
"""
from __future__ import annotations

import argparse
import glob
import io
import os
import re
import subprocess
import sys
from typing import Dict, Iterable, List, Optional, Set, Tuple

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Anything here can change the behaviour of every test -> run everything.
RUN_EVERYTHING = (
    "tests/conftest.py",
    "tests/builders.py",
    "tests/changed_tests.py",
    "pyproject.toml",
    "requirements.txt",
    "requirements-dev.txt",
    "run_tests.ps1",
)

# A test file that reads the source tree as a whole is a guard: always run it.
GUARD_PATTERN = re.compile(r"glob\.glob\(|os\.walk\(|\.rglob\(|ast\.parse\(|getsource\(")

# Paths whose change cannot affect the Python tests at all.
IGNORED_PREFIXES = ("docs/", "clashcontrol/docs/", "plans/", "activity/", "tracker/", "archive/", "archive_old/", "artwork/", ".github/", "data/")
IGNORED_FILES = ("changelog.txt", "backlog.txt", "README.md", "instructions.txt", "CLAUDE.md")


def _norm(path: str) -> str:
    p = path.replace("\\", "/")
    return p[2:] if p.startswith("./") else p


def load_tests(root: str = REPO_ROOT) -> Dict[str, str]:
    """Map repo-relative test file path -> its text."""
    tests: Dict[str, str] = {}
    for full in glob.glob(os.path.join(root, "tests", "**", "test_*.py"), recursive=True):
        rel = _norm(os.path.relpath(full, root))
        with io.open(full, encoding="utf-8", errors="replace") as fh:
            tests[rel] = fh.read()
    return tests


def select(changed: Iterable[str], tests: Dict[str, str]) -> Tuple[Optional[List[str]], List[str]]:
    """Return (selected test files or None for 'run everything', human-readable reasons)."""
    reasons: List[str] = []
    selected: Set[str] = set()
    for raw in changed:
        path = _norm(raw)
        if not path or path in IGNORED_FILES or path.startswith(IGNORED_PREFIXES):
            continue
        if path in RUN_EVERYTHING:
            return None, [f"{path} can affect every test -> full suite"]
        if path.startswith("tests/"):
            if path in tests:
                selected.add(path)
                reasons.append(f"{path}: changed test file")
            continue
        if path.startswith("clashcontrol/translations/") and path.endswith(".json"):
            hit = [p for p, text in tests.items() if "translations" in text or "i18n" in text]
            selected.update(hit)
            reasons.append(f"{path}: {len(hit)} translation/i18n test file(s)")
            continue
        if path.endswith(".py"):
            stem = os.path.splitext(os.path.basename(path))[0]
            if stem == "__init__":
                stem = os.path.basename(os.path.dirname(path)) or stem
            rx = re.compile(r"\b" + re.escape(stem) + r"\b")
            hit = [p for p, text in tests.items() if rx.search(text)]
            if not hit:
                return None, [f"{path}: no test file mentions '{stem}' -> full suite (cannot tell what covers it)"]
            selected.update(hit)
            reasons.append(f"{path}: {len(hit)} test file(s) mention '{stem}'")
            continue
        if path.startswith("clashcontrol/") or "/" not in path:
            # a data/config file of the bot we have no rule for: be safe
            return None, [f"{path}: unknown file type inside the bot -> full suite"]
    guards = sorted(p for p, text in tests.items() if GUARD_PATTERN.search(text))
    selected.update(guards)
    reasons.append(f"{len(guards)} always-on guard test file(s) that scan the whole source tree")
    return sorted(selected), reasons


def git_changed(since: str = "HEAD", root: str = REPO_ROOT) -> List[str]:
    """Files changed vs ``since`` (working tree + index) plus untracked files."""
    def run(*args: str) -> List[str]:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout
        return [line for line in out.splitlines() if line.strip()]

    changed = set(run("diff", "--name-only", since))
    changed.update(run("ls-files", "--others", "--exclude-standard"))
    return sorted(changed)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--since", default="HEAD", help="git ref to diff against (default HEAD = uncommitted changes)")
    ap.add_argument("--explain", action="store_true", help="print the reasons to stderr")
    args = ap.parse_args(argv)
    selected, reasons = select(git_changed(args.since), load_tests())
    if args.explain:
        for line in reasons:
            print("  " + line, file=sys.stderr)
    print("ALL" if selected is None else " ".join(selected))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
