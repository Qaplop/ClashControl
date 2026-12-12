"""Tests for tests/changed_tests.py, the selector behind ``run_tests.ps1 -Changed``.

The selector is a safety tool: a wrong "nothing relevant" answer would let a broken change through
the quick loop, so the fallbacks to the full suite are pinned here.
"""
# pyright: reportPrivateUsage=false
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import changed_tests as ct  # noqa: E402

TESTS = {
    "tests/unit/test_alpha.py": "from clashcontrol import alpha\n",
    "tests/unit/test_beta.py": "import beta_helpers\n",
    "tests/unit/test_scan.py": "import glob\nfiles = glob.glob('clashcontrol/**/*.py')\n",
    "tests/unit/test_i18n_things.py": "from clashcontrol.i18n import t\n",
}


def test_source_change_selects_tests_that_mention_the_module_plus_guards() -> None:
    selected, _ = ct.select(["clashcontrol/alpha.py"], TESTS)
    assert selected == ["tests/unit/test_alpha.py", "tests/unit/test_scan.py"]


def test_whole_word_match_only() -> None:
    selected, _ = ct.select(["clashcontrol/alp.py"], TESTS)
    assert selected is None  # 'alp' is not mentioned as a word anywhere -> cannot tell -> full suite


def test_changed_test_file_selects_itself() -> None:
    selected, _ = ct.select(["tests/unit/test_beta.py"], TESTS)
    assert selected is not None and "tests/unit/test_beta.py" in selected


def test_translations_json_selects_i18n_tests() -> None:
    selected, _ = ct.select(["clashcontrol/translations/de.json"], TESTS)
    assert selected is not None and "tests/unit/test_i18n_things.py" in selected


def test_files_that_can_affect_everything_run_the_full_suite() -> None:
    for path in ("tests/conftest.py", "pyproject.toml", "requirements.txt", "run_tests.ps1"):
        assert ct.select([path], TESTS)[0] is None, path


def test_docs_and_changelog_alone_still_run_the_guards_only() -> None:
    selected, _ = ct.select(["changelog.txt", "clashcontrol/docs/X.md", "plans/p.md"], TESTS)
    assert selected == ["tests/unit/test_scan.py"]


def test_unknown_file_inside_the_bot_falls_back_to_full() -> None:
    assert ct.select(["clashcontrol/some_data.yaml"], TESTS)[0] is None


def test_backslash_paths_are_normalised() -> None:
    selected, _ = ct.select(["clashcontrol\\alpha.py"], TESTS)
    assert selected is not None and "tests/unit/test_alpha.py" in selected
