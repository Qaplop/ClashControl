"""Opt-in cycle profiling: PROFILE_PHASE1 / PROFILE_LEADERBOARDS (tracker #0164)."""

import cProfile
import logging
from pathlib import Path

import pytest

import ClashControl  # noqa: E402


@pytest.mark.parametrize("value,expected", [("3", 3), ("0", 0), ("", 0), ("-2", 0), ("x", 0)])
def test_read_profile_count(monkeypatch: pytest.MonkeyPatch, value: str, expected: int) -> None:
    monkeypatch.setenv("PROFILE_TEST_SWITCH", value)
    assert ClashControl._read_profile_count("PROFILE_TEST_SWITCH") == expected


def test_read_profile_count_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PROFILE_TEST_SWITCH", raising=False)
    assert ClashControl._read_profile_count("PROFILE_TEST_SWITCH") == 0


def test_both_kinds_have_a_switch() -> None:
    assert set(ClashControl._PROFILE_KINDS) == {"phase1", "leaderboards"}
    assert set(ClashControl._profile_remaining) == set(ClashControl._PROFILE_KINDS)


def test_dump_writes_files_and_counts_down(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                           caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(ClashControl, "LOGS_DIR", str(tmp_path))
    monkeypatch.setitem(ClashControl._profile_remaining, "leaderboards", 2)
    prof = cProfile.Profile()
    prof.enable()
    sum(i * i for i in range(1000))
    prof.disable()
    with caplog.at_level(logging.INFO):
        ClashControl._dump_cycle_profile(prof, "leaderboards", "leaderboard posts")
    assert ClashControl._profile_remaining["leaderboards"] == 1
    assert len(list(tmp_path.glob("leaderboards_profile_*.prof"))) == 1
    txt = list(tmp_path.glob("leaderboards_profile_*.txt"))
    assert len(txt) == 1 and "leaderboard posts" in txt[0].read_text(encoding="utf-8")
    assert "[LEADERBOARD-PROFILE] 1 profile run(s) remaining" in caplog.text
