"""Packed current-war rows (tracker #0167): same data for readers, no cost for the collector."""
from __future__ import annotations

import gc
from typing import Any, Dict

import pytest

from clashcontrol.cache_manager import CacheManager
from clashcontrol.war_rows import pack_war_rows, unpack_war_rows, war_row_player_tags


def _rows(count: int = 3) -> Dict[str, Any]:
    return {
        f"#P{i}": {"WarID": "OPP_202612220000", "Player": f"n{i}", "PlayerID": f"#P{i}",
                   "Stars": i, "Total_Dest_Pct": i * 1.5}
        for i in range(count)
    }


def test_round_trip_keeps_rows_and_order() -> None:
    packed = pack_war_rows(_rows())
    assert type(packed) is tuple
    rebuilt = unpack_war_rows(packed)
    assert rebuilt == _rows()
    assert list(rebuilt) == list(_rows())
    assert list(rebuilt["#P1"]) == list(_rows()["#P1"])
    assert list(war_row_player_tags(packed)) == ["#P0", "#P1", "#P2"]


@pytest.mark.parametrize("rows", [
    {},
    {"#A": {"Stars": 1}, "#B": {"Attacks": 1}},                          # different columns
    {"#A": {"Stars": 1, "Attacks": 2}, "#B": {"Attacks": 2, "Stars": 1}},  # different order
    {"#A": {"Stars": 1}, "#B": None},
    {"data": "a"},
])
def test_rows_that_cannot_be_packed_are_kept_as_they_are(rows: Dict[str, Any]) -> None:
    stored = pack_war_rows(rows)
    assert stored is rows
    assert unpack_war_rows(stored) is rows
    assert list(war_row_player_tags(stored)) == list(rows)


def test_packed_rows_are_not_tracked_by_the_collector() -> None:
    """The point of the format: a list, dataclass or tuple subclass inside would undo it."""
    packed = pack_war_rows(_rows(25))
    for _ in range(3):  # inner tuples are dropped before the ones that contain them
        gc.collect()
    assert not gc.is_tracked(packed)


def test_cache_returns_copies_and_clears() -> None:
    cm = CacheManager()
    cm.set_temp_war_stats("#C", _rows())
    assert cm.get_temp_war_stats("#C") == _rows()
    assert list(cm.get_temp_war_player_tags("#C")) == ["#P0", "#P1", "#P2"]

    cm.get_temp_war_stats("#C")["#P1"]["Stars"] = 99
    assert cm.get_temp_war_stats("#C") == _rows()

    cm.set_temp_war_stats("#C", {})
    assert "#C" not in cm.temp_war_stats
    assert cm.get_temp_war_stats("#C") == {}
    assert list(cm.get_temp_war_player_tags("#C")) == []
