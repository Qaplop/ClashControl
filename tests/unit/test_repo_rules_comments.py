"""Pins the comment-hygiene detection of tools/checks/repo_rules.py (check `comments`)."""
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

_PATH = Path(__file__).resolve().parents[2] / "tools" / "checks" / "repo_rules.py"


def _load() -> ModuleType:
    """Import repo_rules.py from its path (tools/checks is not a package).

    Returns:
        The loaded module.
    """
    spec = importlib.util.spec_from_file_location("repo_rules_under_test", _PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules.pop("repo_rules_under_test", None)
    spec.loader.exec_module(module)
    return module


rr = _load()


def _block(n: int, indent: str = "") -> str:
    return "\n".join(f"{indent}# line {i}" for i in range(n))


class TestLongCommentBlocks:
    def test_block_at_the_limit_passes(self) -> None:
        assert rr._long_comment_blocks(_block(rr.MAX_COMMENT_BLOCK) + "\nx = 1\n") == []

    def test_block_over_the_limit_is_reported_with_start_and_size(self) -> None:
        src = "x = 1\n" + _block(rr.MAX_COMMENT_BLOCK + 1) + "\ny = 2\n"
        assert rr._long_comment_blocks(src) == [(2, rr.MAX_COMMENT_BLOCK + 1)]

    def test_block_at_end_of_file_is_reported(self) -> None:
        assert rr._long_comment_blocks(_block(25)) == [(1, 25)]

    def test_blank_line_splits_a_block(self) -> None:
        src = _block(15) + "\n\n" + _block(15) + "\n"
        assert rr._long_comment_blocks(src) == []

    def test_indented_block_counts(self) -> None:
        src = "def f() -> None:\n" + _block(22, "    ") + "\n    pass\n"
        assert rr._long_comment_blocks(src) == [(2, 22)]

    def test_inline_comments_after_code_do_not_count(self) -> None:
        src = "\n".join(f"x{i} = {i}  # note" for i in range(30)) + "\n"
        assert rr._long_comment_blocks(src) == []

    def test_hash_inside_a_string_is_not_a_comment(self) -> None:
        src = "\n".join(f'TAG{i} = "#2JYQ909PC"' for i in range(30)) + "\n"
        assert rr._long_comment_blocks(src) == []


class TestDatedComments:
    def test_full_date_in_a_comment_is_found(self) -> None:
        assert rr._dated("x = 1  # changed 2026-12-13\n# plain\n") == [(1, "# changed 2026-12-13")]

    def test_date_in_code_or_string_is_ignored(self) -> None:
        assert rr._dated('SEASON = "2026-12-13"\n') == []

    def test_month_only_and_build_numbers_are_not_dates(self) -> None:
        assert rr._dated("# season 2026-05, build 224\n") == []
