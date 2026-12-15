"""render_cwl_group_image_cached(): the CWL group PNG is rendered only when the standings change
(tracker #0164, Build 232)."""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Tuple

import pytest

import QBhelperfunctions
from clashcontrol.cache_manager import CACHE

_STANDINGS: List[Dict[str, Any]] = [
    {"clan_tag": "#AAA", "clan_name": "A", "group_rank": 1, "total_stars": 30,
     "total_destruction": 450.0, "cwl_ended": 0, "league_rank": "Master League I"},
    {"clan_tag": "#BBB", "clan_name": "B", "group_rank": 2, "total_stars": 27,
     "total_destruction": 410.5, "cwl_ended": 0, "league_rank": "Master League I"},
]


@pytest.fixture
def renders(monkeypatch: pytest.MonkeyPatch) -> List[Tuple[str, str]]:
    """Replace the matplotlib render with a counter; each render returns distinct bytes."""
    calls: List[Tuple[str, str]] = []

    def _fake(standings: List[Dict[str, Any]], season: str, tag: str = "") -> bytes:
        calls.append((season, tag))
        return f"png-{len(calls)}".encode()

    monkeypatch.setattr(QBhelperfunctions, "generate_cwl_group_image", _fake)
    monkeypatch.setattr(CACHE, "cwl_group_image_cache", {})
    return calls


def test_unchanged_standings_reuse_png(renders: List[Tuple[str, str]]) -> None:
    first = QBhelperfunctions.render_cwl_group_image_cached(_STANDINGS, "2026-12", "#AAA")
    again = QBhelperfunctions.render_cwl_group_image_cached(copy.deepcopy(_STANDINGS), "2026-12", "#aaa")
    assert again == first
    assert len(renders) == 1


def test_changed_standings_render_again(renders: List[Tuple[str, str]]) -> None:
    first = QBhelperfunctions.render_cwl_group_image_cached(_STANDINGS, "2026-12", "#AAA")
    changed = copy.deepcopy(_STANDINGS)
    changed[1]["total_stars"] = 31
    second = QBhelperfunctions.render_cwl_group_image_cached(changed, "2026-12", "#AAA")
    assert second != first
    assert len(renders) == 2


def test_new_season_renders_again(renders: List[Tuple[str, str]]) -> None:
    QBhelperfunctions.render_cwl_group_image_cached(_STANDINGS, "2026-12", "#AAA")
    QBhelperfunctions.render_cwl_group_image_cached(_STANDINGS, "2027-01", "#AAA")
    assert len(renders) == 2


def test_each_highlighted_clan_has_its_own_image(renders: List[Tuple[str, str]]) -> None:
    a = QBhelperfunctions.render_cwl_group_image_cached(_STANDINGS, "2026-12", "#AAA")
    b = QBhelperfunctions.render_cwl_group_image_cached(_STANDINGS, "2026-12", "#BBB")
    assert a != b
    assert QBhelperfunctions.render_cwl_group_image_cached(_STANDINGS, "2026-12", "#AAA") == a
    assert len(renders) == 2
