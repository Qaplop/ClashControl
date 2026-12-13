"""QBcore.set_cycle_phase() / format_cycle_phases(): the per-cycle [CYCLE-PHASES] line (#0164)."""

from typing import Iterator, List

import pytest

import QBcore


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[List[float]]:
    """Fake monotonic/process_time clocks: [wall, cpu], advanced by the test."""
    now = [100.0, 10.0]
    monkeypatch.setattr(QBcore.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(QBcore.time, "process_time", lambda: now[1])
    monkeypatch.setattr(QBcore, "current_cycle_phase", "idle")
    monkeypatch.setattr(QBcore, "_phase_running", None)
    monkeypatch.setattr(QBcore, "_phase_totals", {})
    yield now


def _advance(now: List[float], wall: float, cpu: float) -> None:
    now[0] += wall
    now[1] += cpu


def test_phases_are_timed_in_order(clock: List[float]) -> None:
    QBcore.set_cycle_phase("cycle-start", reset=True)
    assert QBcore.current_cycle_phase == "cycle-start"
    _advance(clock, 5.0, 4.5)
    QBcore.set_cycle_phase("phase1-fetch")
    _advance(clock, 30.0, 25.0)
    QBcore.set_cycle_phase("post-cycle")
    assert QBcore.current_cycle_phase == "post-cycle"
    line = QBcore.format_cycle_phases()
    assert line == "[CYCLE-PHASES] wall/cpu s: cycle-start=5.0/4.5 phase1-fetch=30.0/25.0 | total=35.0/29.5"


def test_reset_drops_previous_cycle_and_sleep(clock: List[float]) -> None:
    QBcore.set_cycle_phase("cycle-start", reset=True)
    _advance(clock, 3.0, 3.0)
    QBcore.set_cycle_phase("post-cycle")
    QBcore.set_cycle_phase("sleep")
    _advance(clock, 240.0, 1.0)
    QBcore.set_cycle_phase("cycle-start", reset=True)  # next cycle: sleep is not booked
    _advance(clock, 2.0, 1.5)
    QBcore.set_cycle_phase("post-cycle")
    assert QBcore.format_cycle_phases() == "[CYCLE-PHASES] wall/cpu s: cycle-start=2.0/1.5 | total=2.0/1.5"


def test_repeated_phase_accumulates(clock: List[float]) -> None:
    QBcore.set_cycle_phase("phase3-file-processing", reset=True)
    _advance(clock, 1.0, 1.0)
    QBcore.set_cycle_phase("phase3b-finalize")
    _advance(clock, 0.5, 0.5)
    QBcore.set_cycle_phase("phase3-file-processing")
    _advance(clock, 2.0, 1.0)
    QBcore.set_cycle_phase("post-cycle")
    assert "phase3-file-processing=3.0/2.0 phase3b-finalize=0.5/0.5" in QBcore.format_cycle_phases()


def test_empty_before_any_phase_closed(clock: List[float]) -> None:
    assert QBcore.format_cycle_phases() == ""
    QBcore.set_cycle_phase("cycle-start", reset=True)
    assert QBcore.format_cycle_phases() == ""
