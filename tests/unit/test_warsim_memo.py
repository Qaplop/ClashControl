"""Monte Carlo result memo in QBwarsim (tracker #0164, Build 232).

monte_carlo_war_prediction() returns the stored result while every simulation input is
unchanged, so an unchanged war keeps the same posted win percentage and costs no CPU.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

import pytest

import QBwarsim


@pytest.fixture
def counted(monkeypatch: pytest.MonkeyPatch) -> List[Tuple[Any, ...]]:
    """Count calls of the uncached simulation; each call returns a distinct result."""
    calls: List[Tuple[Any, ...]] = []

    def _fake(war_data: Dict[str, Any], clan_tag: str, n_sim: int, my: Optional[str],
              opp: Optional[str], skill: Optional[Dict[str, float]]) -> Tuple[int, int, int, int]:
        calls.append((clan_tag, n_sim))
        return (len(calls), 0, 0, 0)

    QBwarsim.clear_monte_carlo_memo()
    monkeypatch.setattr(QBwarsim, "_monte_carlo_war_prediction_uncached", _fake)
    return calls


def test_unchanged_war_reuses_result(sample_war_data: Dict[str, Any], counted: List[Tuple[Any, ...]]) -> None:
    first = QBwarsim.monte_carlo_war_prediction(sample_war_data, "#CLAN1")
    again = QBwarsim.monte_carlo_war_prediction(copy.deepcopy(sample_war_data), "#CLAN1")
    assert again == first
    assert len(counted) == 1


def _add_attack(wd: Dict[str, Any]) -> None:
    wd["clan"]["members"][0].setdefault("attacks", []).append({"defenderTag": "#O2", "stars": 3})


def _change_stars(wd: Dict[str, Any]) -> None:
    wd["opponent"]["stars"] = int(wd["opponent"].get("stars", 0)) + 1


def _change_th(wd: Dict[str, Any]) -> None:
    wd["opponent"]["members"][0]["townhall"] = 9


def _change_attacks_per_member(wd: Dict[str, Any]) -> None:
    wd["attacks_per_member"] = 1


@pytest.mark.parametrize("mutate", [_add_attack, _change_stars, _change_th, _change_attacks_per_member])
def test_changed_war_simulates_again(sample_war_data: Dict[str, Any], counted: List[Tuple[Any, ...]], mutate: Any) -> None:
    QBwarsim.monte_carlo_war_prediction(sample_war_data, "#CLAN1")
    changed = copy.deepcopy(sample_war_data)
    mutate(changed)
    QBwarsim.monte_carlo_war_prediction(changed, "#CLAN1")
    assert len(counted) == 2


@pytest.mark.parametrize("kwargs", [
    {"clan_tag": "#OTHER"},
    {"n_sim": 500},
    {"cwl_league_my": "Champion League I"},
    {"cwl_league_opp": "Master League II"},
    {"player_skill_factors": {"#P1": 1.2}},
])
def test_other_arguments_are_part_of_the_key(sample_war_data: Dict[str, Any], counted: List[Tuple[Any, ...]], kwargs: Dict[str, Any]) -> None:
    QBwarsim.monte_carlo_war_prediction(sample_war_data, "#CLAN1")
    call: Dict[str, Any] = {"clan_tag": "#CLAN1", **kwargs}
    QBwarsim.monte_carlo_war_prediction(sample_war_data, **call)
    assert len(counted) == 2


def test_memo_is_bounded(sample_war_data: Dict[str, Any], counted: List[Tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(QBwarsim, "_MC_MEMO_MAX", 3)
    for i in range(5):
        QBwarsim.monte_carlo_war_prediction(sample_war_data, f"#T{i}")
    assert len(QBwarsim._mc_memo) == 3  # pyright: ignore[reportPrivateUsage]
    QBwarsim.monte_carlo_war_prediction(sample_war_data, "#T0")  # evicted: simulates again
    assert len(counted) == 6


def test_real_simulation_is_stable_while_war_unchanged(sample_war_data: Dict[str, Any]) -> None:
    QBwarsim.clear_monte_carlo_memo()
    results = {QBwarsim.monte_carlo_war_prediction(sample_war_data, "#CLAN1", n_sim=200) for _ in range(5)}
    assert len(results) == 1
