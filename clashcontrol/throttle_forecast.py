"""Throttle-backlog forecasting: pure helpers behind the `[THROTTLE-FORECAST]` log line and the
CYCLE-SUMMARY backlog note (2026-12-06).

Why: the `[THROTTLE]` count and the summary's `backlog=` are not forecasts. They are the number of
inactive clans OVERDUE when the cycle started (summary: minus the ones polled this cycle). After the
2026-12-05/06 FTS5 outage the first catch-up cycle logged `backlog=806`, ran 56 minutes, and the next
cycle then found 66,733 overdue — nothing in the log could have predicted that, nor said where it came
from. These helpers add what was missing, without changing any scheduling behaviour:

  * why clans are overdue (never updated / past the 22 h re-check / forced by `war_ended` metadata),
  * how many more become due in the next hours (a wave about to arrive),
  * how many became due *during* a long cycle (so the summary's backlog isn't silently stale),
  * how many cycles / minutes the backlog needs to drain at the 5,000-per-cycle cap.

The cap itself (`_MAX_INACTIVE_PER_CYCLE` in ClashControl.py) is deliberately NOT touched: it is a
measured value (see the comment there and PERFORMANCE_TUNING.md).
📖 ../clashcontrol/docs/CLAN_AND_WAR_CYCLE_ARCHITECTURE.md § Thundering-herd guard
"""
from __future__ import annotations

import bisect
import math
from typing import Dict, List, Optional, Tuple

# Order and labels of the overdue-by-reason breakdown (keys written by ClashControl.py's categorize loop).
REASONS: Tuple[Tuple[str, str], ...] = (
    ("due_22h", "past 22h re-check"),
    ("never_updated", "never updated"),
    ("war_ended", "forced by war_ended metadata"),
    ("parse_error", "unparseable timestamp"),
)

# Upcoming-due horizon the categorize loop collects, in seconds (6 h).
UPCOMING_HORIZON_S = 6 * 3600


def new_reason_counter() -> Dict[str, int]:
    """Fresh zeroed overdue-by-reason counter."""
    return {key: 0 for key, _ in REASONS}


def arrivals_during(upcoming_seconds_until_due: List[float], duration_s: float) -> int:
    """How many clans (from the sorted seconds-until-due list) became due within `duration_s`.

    The list must be sorted ascending (the categorize loop sorts it once per cycle)."""
    if duration_s <= 0 or not upcoming_seconds_until_due:
        return 0
    return bisect.bisect_right(upcoming_seconds_until_due, duration_s)


def estimate_drain(
    deferred: int,
    cap: int,
    upcoming_2h: int,
    cycle_seconds: Optional[float],
    pause_s: int = 30,
) -> Tuple[Optional[int], Optional[float], bool]:
    """Estimates how long the `deferred` clans need to drain at `cap` generic clans per cycle.

    New clans keep becoming due, so the net drain per cycle is `cap` minus the arrivals per cycle,
    taking the next 2 h arrival rate (`upcoming_2h`) as the rate. Returns (cycles, minutes, draining):
    `draining` False = arrivals match or exceed the cap, so the backlog won't shrink at the current
    rate (cycles/minutes None). `minutes` is None when the cycle length is unknown (first cycle
    after a restart). A heuristic — it assumes the cycle length stays as it was last time."""
    if deferred <= 0:
        return 0, 0.0, True
    arrivals_per_cycle = 0.0
    if cycle_seconds and cycle_seconds > 0:
        arrivals_per_cycle = upcoming_2h * (cycle_seconds + pause_s) / 7200.0
    net = cap - arrivals_per_cycle
    if net <= 0:
        return None, None, False
    cycles = math.ceil(deferred / net)
    minutes = cycles * (cycle_seconds + pause_s) / 60.0 if cycle_seconds and cycle_seconds > 0 else None
    return cycles, minutes, True


def format_forecast(
    overdue_total: int,
    by_reason: Dict[str, int],
    deferred: int,
    cap: int,
    upcoming_seconds_until_due: List[float],
    cycle_seconds: Optional[float],
) -> str:
    """The `[THROTTLE-FORECAST]` text (without the tag): breakdown of the overdue clans, the wave about
    to arrive, and the estimated drain time."""
    parts = [f"overdue {overdue_total:,}"]
    breakdown = [f"{by_reason.get(key, 0):,} {label}" for key, label in REASONS if by_reason.get(key, 0)]
    if breakdown:
        parts.append("(" + ", ".join(breakdown) + ")")
    up_1h = arrivals_during(upcoming_seconds_until_due, 3600)
    up_2h = arrivals_during(upcoming_seconds_until_due, 7200)
    up_6h = len(upcoming_seconds_until_due)
    parts.append(f"| due soon (warless): +{up_1h:,} in 1h, +{up_2h:,} in 2h, +{up_6h:,} in 6h")
    if deferred > 0:
        cycles, minutes, draining = estimate_drain(deferred, cap, up_2h, cycle_seconds)
        if not draining:
            parts.append(f"| NOT draining: arrivals (~{up_2h:,}/2h) outpace the {cap:,}/cycle cap")
        else:
            eta = f"~{cycles} cycle(s)"
            if minutes is not None:
                eta += f" = ~{minutes:.0f} min at {cycle_seconds:.0f}s/cycle"
            else:
                eta += " (cycle length unknown yet)"
            parts.append(f"| est. drain {eta}")
    return " ".join(parts)


def format_summary_suffix(arrived: int, duration_s: float) -> str:
    """Suffix for the CYCLE-SUMMARY `Throttle` line: the backlog there is the start-of-cycle snapshot
    minus the clans polled, so it misses everything that became due while a long cycle was running."""
    if arrived <= 0:
        return ""
    return f" (+~{arrived:,} more became due during this {duration_s / 60:.1f} min cycle)"
