"""[LOOP-LAG] log levels (log-noise reduction, 2026-10-10).

Routine stalls (the gen-2 GC pauses, hundreds a day on PROD, well inside Discord's 3 s ACK
deadline) are logged at INFO; only stalls of 2 s or more, where an interaction is at real risk
of missing its deadline, stay at WARNING. Real blocking sleeps, no mocked clock: the watchdog
measures wall time, so this is what it sees on PROD.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time

import pytest

os.environ.setdefault("DISCORD_TOKEN", "test-token")
import ClashControl  # noqa: E402


@pytest.mark.asyncio
async def test_short_stall_info_long_stall_warning(caplog):
    caplog.set_level(logging.INFO)
    task = asyncio.create_task(ClashControl.event_loop_lag_watchdog())
    try:
        await asyncio.sleep(0.15)  # watchdog started and sleeping
        time.sleep(0.8)  # 0.5 s < stall < 2 s
        await asyncio.sleep(0.25)
        time.sleep(2.1)  # stall >= 2 s
        await asyncio.sleep(0.25)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    stalls = [r for r in caplog.records if "Event loop stalled" in r.getMessage()]
    assert [r.levelno for r in stalls] == [logging.INFO, logging.WARNING]


@pytest.mark.asyncio
async def test_stall_line_carries_gc_classification(caplog):
    """#0163: the stall line says whether garbage collection explains it, and keeps its old prefix."""
    from clashcontrol import loop_diagnostics as ld

    caplog.set_level(logging.INFO)
    saved = (list(ld._gc_ring), ld._gc_active)
    task = asyncio.create_task(ClashControl.event_loop_lag_watchdog())
    try:
        await asyncio.sleep(0.15)
        time.sleep(0.7)  # plain blocking sleep: no GC recorded -> NON-GC
        await asyncio.sleep(0.25)
        t0 = time.monotonic()
        time.sleep(0.7)
        ld._gc_ring.append((t0, time.monotonic(), 2))  # pretend the whole stall was a gen-2 pause
        await asyncio.sleep(0.25)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        ld._gc_ring.clear()
        ld._gc_ring.extend(saved[0])
        ld._gc_active = saved[1]
    msgs = [r.getMessage() for r in caplog.records if "Event loop stalled" in r.getMessage()]
    # Unrelated stalls (a loaded parallel run, a real GC) may add lines; assert the two we caused.
    assert any(m.endswith("→ NON-GC") and "ACK deadline is 3s" in m for m in msgs)
    assert any(m.endswith("→ GC") and "(gen-2)" in m for m in msgs)
