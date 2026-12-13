"""Event-loop stall diagnostics (tracker #0163): stack sampler, GC classification, heap census.

The sampler is driven with a fake clock and injected dependencies; one test uses the real thread
with small thresholds. Module-level state in loop_diagnostics (GC ring, heartbeat) is restored
after each test so the tests are parallel-safe and order-independent.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections import Counter
from types import SimpleNamespace

import pytest

os.environ.setdefault("DISCORD_TOKEN", "test-token")
from clashcontrol import loop_diagnostics as ld  # noqa: E402
from clashcontrol import mem_diagnostics as md  # noqa: E402


@pytest.fixture(autouse=True)
def _restore_state():
    ring = list(ld._gc_ring)
    active = ld._gc_active
    beat = ld._heartbeat
    tid = ld._loop_thread_id if hasattr(ld, "_loop_thread_id") else None
    yield
    ld.stop_stall_sampler()
    ld._gc_ring.clear()
    ld._gc_ring.extend(ring)
    ld._gc_active = active
    ld._heartbeat = beat
    if hasattr(ld, "_loop_thread_id"):
        ld._loop_thread_id = tid


def _make(heartbeat, *, frames=None, tid=1, after_s=2.0, cap=20):
    log = logging.getLogger(f"test.loopstall.{id(heartbeat)}")
    log.setLevel(logging.DEBUG)
    log.propagate = False
    records: list[logging.LogRecord] = []

    class _H(logging.Handler):
        def emit(self, record):
            records.append(record)

    log.handlers = [_H()]
    sampler = ld.StallSampler(
        after_s=after_s,
        max_per_hour=cap,
        get_heartbeat=lambda: heartbeat[0],
        get_thread_id=lambda: tid,
        get_phase=lambda: "phase3-file-processing",
        get_frames=(lambda: frames) if frames is not None else (lambda: {}),
        logger=log,
    )
    return sampler, records


def _frame():
    return __import__("sys")._getframe(1)


def test_no_sample_while_heartbeat_advances():
    hb = [100.0]
    s, recs = _make(hb)
    for t in (100.5, 101.0, 101.9):
        s.poll(t)
    hb[0] = 101.9
    s.poll(103.0)
    assert recs == []


def test_one_sample_at_threshold_second_only_past_triple():
    hb = [100.0]
    s, recs = _make(hb, frames={1: _frame()})
    s.poll(101.0)
    assert recs == []
    s.poll(102.1)  # age 2.1 >= 2.0 -> first sample
    s.poll(103.0)
    s.poll(105.0)  # still < 3x threshold (6.0)
    assert len(recs) == 1
    assert recs[0].levelno == logging.WARNING
    msg = recs[0].getMessage()
    assert "[LOOP-STALL]" in msg and "phase3-file-processing" in msg
    assert "test_one_sample_at_threshold_second_only_past_triple" in msg
    s.poll(106.5)  # age 6.5 >= 6.0 -> second sample
    s.poll(110.0)  # no third
    assert len(recs) == 2
    assert "sample 2" in recs[1].getMessage()


def test_new_stall_after_heartbeat_resumes_samples_again():
    hb = [100.0]
    s, recs = _make(hb, frames={1: _frame()})
    s.poll(102.5)
    hb[0] = 103.0
    s.poll(103.5)  # recovered
    s.poll(105.5)  # new stall, age 2.5
    assert len(recs) == 2


def test_hourly_cap_and_single_notice():
    hb = [100.0]
    s, recs = _make(hb, frames={1: _frame()}, cap=2)
    now = 100.0
    for _ in range(5):
        hb[0] = now
        now += 3.0
        s.poll(now)  # each a fresh 3 s stall
    warnings = [r for r in recs if r.levelno == logging.WARNING]
    notices = [r for r in recs if "capped" in r.getMessage()]
    assert len(warnings) == 2
    assert len(notices) == 1


def test_missing_thread_or_frame_does_not_raise():
    hb = [100.0]
    s, recs = _make(hb, frames={}, tid=None)
    s.poll(103.0)
    assert len(recs) == 1 and "not available" in recs[0].getMessage()


def test_gc_dominated_stall_logs_info_without_stack():
    hb = [100.0]
    s, recs = _make(hb, frames={1: _frame()})
    ld._gc_ring.clear()
    ld._gc_active = None
    ld._gc_ring.append((100.2, 102.5, 2))
    s.poll(102.6)
    assert len(recs) == 1
    assert recs[0].levelno == logging.INFO
    assert "gen-2" in recs[0].getMessage() and "no stack" in recs[0].getMessage()


def test_classify_stall_gc_vs_non_gc():
    ld._gc_ring.clear()
    ld._gc_active = None
    ld._gc_ring.append((10.0, 13.0, 2))
    gc_s, gen, is_gc = ld.classify_stall(3.5, 9.8, now=13.3)
    assert gen == 2 and is_gc and gc_s == pytest.approx(3.0)
    gc_s, gen, is_gc = ld.classify_stall(10.0, 5.0, now=15.0)
    assert not is_gc  # 3 s of 10 s
    gc_s, gen, is_gc = ld.classify_stall(1.0, 20.0, now=21.0)
    assert gc_s == 0.0 and gen == -1 and not is_gc


def test_gc_callback_records_pause_and_in_progress():
    ld._gc_ring.clear()
    ld._gc_active = None
    ld.on_gc_callback("start", {"generation": 1})
    time.sleep(0.02)
    secs, gen = ld.gc_overlap(time.monotonic() - 1.0)
    assert gen == 1 and secs > 0  # still running counts
    ld.on_gc_callback("stop", {"generation": 1})
    assert len(ld._gc_ring) == 1 and ld._gc_active is None
    ld.on_gc_callback("stop", {"generation": 1})  # stray stop must not raise or append
    assert len(ld._gc_ring) == 1


def test_format_stack_innermost_last_without_source_or_locals():
    lines = ld.format_stack(_frame())
    assert lines[-1].endswith("test_format_stack_innermost_last_without_source_or_locals")
    assert all(":" in ln for ln in lines)


@pytest.mark.asyncio
async def test_current_task_info_names_task():
    loop = asyncio.get_running_loop()
    box: dict[str, str] = {}

    async def _probe():
        # Peek from a different thread while this task is the running one.
        t = threading.Thread(target=lambda: box.setdefault("v", ld._current_task_info(loop)))
        t.start()
        t.join()

    await asyncio.create_task(_probe(), name="probe-task")
    # From another thread asyncio.current_task(loop) may legitimately see the running task or
    # none/unknown; it must never raise and must always return a task= description.
    assert box["v"].startswith("task=")


@pytest.mark.asyncio
async def test_real_thread_samples_blocking_sync_helper(caplog):
    caplog.set_level(logging.INFO)
    loop = asyncio.get_running_loop()
    ld.register_loop_thread()

    def _blocking_helper_for_test():
        time.sleep(0.9)

    async def _beater():
        while True:
            ld.beat()
            await asyncio.sleep(0.02)

    beater = asyncio.create_task(_beater(), name="beater")
    await asyncio.sleep(0.1)
    ld.start_stall_sampler(after_s=0.4, max_per_hour=5, loop=loop, interval_s=0.05)
    try:
        _blocking_helper_for_test()  # blocks the loop (and the beater) for 0.9 s
        await asyncio.sleep(0.2)
    finally:
        beater.cancel()
        ld.stop_stall_sampler()
    stalls = [r for r in caplog.records if r.getMessage().startswith("[LOOP-STALL] loop blocked")]
    # >= 1, not == 1: under a loaded parallel run the heartbeat can be late before the block starts,
    # pushing the stall past 3x the threshold (second sample). Exact counts: fake-clock tests above.
    assert 1 <= len(stalls) <= 2
    assert "_blocking_helper_for_test" in stalls[0].getMessage()


def test_start_sampler_is_idempotent():
    t1 = ld.start_stall_sampler(after_s=5.0, interval_s=0.05)
    t2 = ld.start_stall_sampler(after_s=5.0, interval_s=0.05)
    assert t1 is not None and t2 is None
    ld.stop_stall_sampler()


# --- heap census ---------------------------------------------------------------------------

def test_heap_census_counts_and_formats_delta():
    class _Marker:
        pass

    keep = [_Marker() for _ in range(7)]
    census = md.heap_census()
    key = f"{_Marker.__module__}.{_Marker.__qualname__}"
    assert census[key] == 7
    prev = Counter({key: 2, "builtins.gone": 5})
    lines = md.format_heap_census(census, prev, 0.12, top=10**9)
    assert lines[0].startswith("[HEAP-CENSUS]") and "census took 0.12s" in lines[0]
    assert any(key in ln and "+5 vs previous" in ln for ln in lines)
    assert any("fastest growth" in ln for ln in lines)
    del keep


def test_run_heap_census_first_and_second_call():
    md._previous_census = None
    first = md.run_heap_census(top=3)
    assert len(first) == 4 and all("vs previous" not in ln for ln in first[1:])
    second = md.run_heap_census(top=3)
    assert any("vs previous" in ln for ln in second)
    md._previous_census = None


# --- gauges --------------------------------------------------------------------------------

def test_gauges_include_history_and_lazy_caches_and_tolerate_missing():
    cache = SimpleNamespace(
        clan_history={"#A": [1, 2, 3], "#B": [4]},
        history_cache={("#A", 1, 2026, None): [1, 2], ("#B", None, None, None): []},
        _league_war_cache={"x": 1},
        _league_group_cache={},
        _player_cache={"p": 1, "q": 2},
        clan_name_cache={"#A": {}},
        clan_dt_cache={},
    )
    line = md.format_mem_gauges(cache)
    assert "clan_history=2/4" in line
    assert "history_cache=2/2" in line
    assert "league_war_cache=1" in line and "player_cache=2" in line
    # A cache lacking the new attributes must simply omit those fields.
    assert "clan_history" not in md.format_mem_gauges(SimpleNamespace())
