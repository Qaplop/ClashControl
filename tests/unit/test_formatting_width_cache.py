"""Width measurement caches in clashcontrol/formatting.py (tracker #0164, Build 232).

Leaderboard layout measures every prefix of every player name; the per-character width and
the finished player cell are memoized. The results must match an uncached computation.
"""

from __future__ import annotations

import pytest

from clashcontrol import formatting


@pytest.mark.parametrize("name", ["Alice", "ᗷᗩᑎᘜ⚡", "東京タワー", "صكار الشويلات", "a‍b", "ʙʟɪɴᴅ", ""])
def test_width_matches_per_character_sum(name: str) -> None:
    expected = 0.0
    for ch in name:
        expected += formatting._discord_char_width.__wrapped__(ch)  # pyright: ignore[reportPrivateUsage, reportFunctionMemberAccess]
    assert formatting.text_display_width_float(name) == expected


def test_zero_width_characters_count_zero() -> None:
    assert formatting.text_display_width_float("‍️́") == 0.0


@pytest.mark.parametrize("name", ["Alice", "ᗷᗩᑎᘜ⚡", "صكار الشويلات", "a very long player name indeed"])
def test_player_cell_cached_result_equals_fresh_result(name: str) -> None:
    fresh = formatting.best_practice_player_cell.__wrapped__(name, 15)  # pyright: ignore[reportFunctionMemberAccess]
    assert formatting.best_practice_player_cell(name, 15) == fresh
    before = formatting.best_practice_player_cell.cache_info().hits
    assert formatting.best_practice_player_cell(name, 15) == fresh
    assert formatting.best_practice_player_cell.cache_info().hits == before + 1
