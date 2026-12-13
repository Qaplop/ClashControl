"""Tests for clashcontrol/scripts/log_time_gaps.py (gap finder for update-cycle analysis)."""

from pathlib import Path
from typing import List

import pytest

from clashcontrol.scripts import log_time_gaps as ltg


def _write(path: Path, lines: List[str]) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


CYCLE_LOG = [
    "2026-12-13 10:00:00,000 [INFO] Sleeping for 240 seconds. (cycle took 60.0s) Press CTRL+C now to terminate.",
    "2026-12-13 10:03:00,000 [INFO] [LOOP-LAG] Last 300s: max=0.49s",
    "2026-12-13 10:04:00,000 [INFO] [CYCLE-START] Beginning update cycle at 09:04:00 UTC",
    "2026-12-13 10:04:01,000 [INFO] Starting clan war info updates...",
    "2026-12-13 10:04:06,500 [INFO] [CATEGORIZE-TIMING] Categorized 550000 clan(s) in 5.500s",
    "2026-12-13 10:04:07,000 [WARNING] [COC-API-SLOW] get_league_war(#2PQ8) completed in 3.1s",
    "Traceback-like continuation line without a timestamp",
    "2026-12-13 10:04:09,000 [INFO] [CYCLE-END] Update cycle completed in 9.0s",
    "2026-12-13 10:04:09,100 [INFO] Sleeping for 290 seconds. (cycle took 9.0s) Press CTRL+C now to terminate.",
    "2026-12-13 10:09:00,000 [INFO] [CYCLE-START] Beginning update cycle at 09:09:00 UTC",
    "2026-12-13 10:09:01,000 [INFO] Starting clan war info updates...",
    "2026-12-13 10:09:05,000 [INFO] [CATEGORIZE-TIMING] Categorized 550100 clan(s) in 4.000s",
    "2026-12-13 10:09:06,000 [INFO] [CYCLE-END] Update cycle completed in 6.0s",
]


def test_sleep_gaps_skipped_by_default(tmp_path: Path) -> None:
    log = _write(tmp_path / "a.log", CYCLE_LOG)
    stats = ltg.ScanStats()
    gaps = list(ltg.iter_gaps([log], stats=stats))
    assert all("Sleeping for" not in g.line_from for g in gaps)
    assert stats.skipped_sleep == 3  # sleep->summary, summary->start, sleep->start
    assert stats.cycles == 2


def test_include_sleep_keeps_them(tmp_path: Path) -> None:
    log = _write(tmp_path / "a.log", CYCLE_LOG)
    top = ltg.top_gaps(ltg.iter_gaps([log], include_sleep=True), 1)
    assert "Sleeping for 290" in top[0].line_from


def test_in_cycle_drops_idle_gaps(tmp_path: Path) -> None:
    log = _write(tmp_path / "a.log", CYCLE_LOG)
    gaps = list(ltg.iter_gaps([log], in_cycle=True))
    # never the idle gap from the LOOP-LAG summary to the cycle start
    assert all("[LOOP-LAG] Last" not in g.line_from for g in gaps)
    assert all(g.cycle_start is not None for g in gaps)
    assert max(gaps).seconds == pytest.approx(5.5)
    assert len(gaps) == 7  # 4 gaps in cycle 1, 3 in cycle 2


def test_without_in_cycle_gaps_outside_cycles_count(tmp_path: Path) -> None:
    lines = CYCLE_LOG[:8] + [
        "2026-12-13 10:04:20,000 [INFO] [DB-MAINT] nightly maintenance started",
        "2026-12-13 10:04:50,000 [INFO] [DB-MAINT] nightly maintenance done",
    ]
    log = _write(tmp_path / "a.log", lines)
    assert ltg.top_gaps(ltg.iter_gaps([log]), 1)[0].seconds == pytest.approx(30.0)
    assert ltg.top_gaps(ltg.iter_gaps([log], in_cycle=True), 1)[0].seconds == pytest.approx(5.5)


def test_include_sleep_keeps_gap_into_cycle_start(tmp_path: Path) -> None:
    log = _write(tmp_path / "a.log", CYCLE_LOG)
    gaps = list(ltg.iter_gaps([log], include_sleep=True))
    assert any("[CYCLE-START]" in g.line_to and g.seconds == pytest.approx(60.0) for g in gaps)


def test_top_gaps_sorted_and_bounded(tmp_path: Path) -> None:
    log = _write(tmp_path / "a.log", CYCLE_LOG)
    top = ltg.top_gaps(ltg.iter_gaps([log], in_cycle=True), 3)
    assert [round(g.seconds, 1) for g in top] == [5.5, 4.0, 2.0]


def test_since_marker_uses_last_occurrence_across_files(tmp_path: Path) -> None:
    a = _write(tmp_path / "a.log", CYCLE_LOG[:8])
    b = _write(tmp_path / "b.log", CYCLE_LOG[8:])
    stats = ltg.ScanStats()
    gaps = list(ltg.iter_gaps([a, b], since_marker="[CYCLE-START]", in_cycle=True, stats=stats))
    assert stats.cycles == 1
    assert {g.cycle_start for g in gaps} == {"2026-12-13 10:09:00,000"}


def test_missing_marker_scans_everything(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    log = _write(tmp_path / "a.log", CYCLE_LOG)
    gaps = list(ltg.iter_gaps([log], since_marker="no such text"))
    assert gaps
    assert "not found" in capsys.readouterr().out


def test_signature_masks_volatile_parts() -> None:
    a = ltg.gap_signature("2026-12-13 10:04:06,500 [INFO] [CATEGORIZE-TIMING] Categorized 550000 clan(s) in 5.500s")
    b = ltg.gap_signature("2026-12-13 11:00:00,000 [WARNING] [CATEGORIZE-TIMING] Categorized 12 clan(s) in 4.1s")
    assert a == b == "[CATEGORIZE-TIMING] Categorized N clan(s) in Ns"
    assert ltg.gap_signature("2026-12-13 10:00:00,000 [INFO] Fetching #2PQ8LJ from API") == "Fetching #TAG from API"


def test_group_by_to_merges_recurring_step(tmp_path: Path) -> None:
    log = _write(tmp_path / "a.log", CYCLE_LOG)
    rows = ltg.group_gaps(ltg.iter_gaps([log], in_cycle=True), min_gap=1.0, by="to")
    sig, count, total, largest = rows[0]
    assert sig.startswith("[CATEGORIZE-TIMING]")
    assert count == 2 and total == pytest.approx(9.5)
    assert largest.seconds == pytest.approx(5.5)


def test_group_min_gap_filters(tmp_path: Path) -> None:
    log = _write(tmp_path / "a.log", CYCLE_LOG)
    rows = ltg.group_gaps(ltg.iter_gaps([log], in_cycle=True), min_gap=10.0)
    assert rows == []


def test_snippet_strips_any_level() -> None:
    assert ltg._snippet("2026-12-13 10:04:07,000 [WARNING] slow call") == "slow call"
    assert ltg._snippet("2026-12-13 10:04:07,000 [INFO] ok") == "ok"
    assert ltg._snippet("no timestamp here") == "no timestamp here"


def test_main_reports_and_missing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    log = _write(tmp_path / "a.log", CYCLE_LOG)
    assert ltg.main(["--log", str(log), "--in-cycle", "--top", "2"]) == 0
    out = capsys.readouterr().out
    assert "inside update cycles" in out and "GAP: 5.500s" in out
    assert ltg.main(["--log", str(log), "--in-cycle", "--group", "--group-by", "to"]) == 0
    assert "ENDED BY: [CATEGORIZE-TIMING]" in capsys.readouterr().out
    assert ltg.main(["--log", str(tmp_path / "missing.log")]) == 1
