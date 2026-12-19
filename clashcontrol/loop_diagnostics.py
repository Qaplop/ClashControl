"""Event-loop stall diagnostics (tracker #0163; plan: plans/tracker-0163-event-loop-stalls.md).

PROD shows two classes of event-loop stalls (the thing users feel as an unresponsive bot, and
what makes a Discord interaction miss its 3 s ACK deadline):

  * Class A — automatic garbage collection. CPython's collector holds the GIL for the whole
    pause, so nothing else in the process runs. Already visible as ``[GC-AUTO]`` lines.
  * Class B — everything else (synchronous work on the loop thread, a blocking call, ...).
    The log could not say what the loop was doing. That is what this module adds.

Pieces (all diagnostic-only: they never raise into the bot and never change behaviour):

``beat()`` / ``register_loop_thread()``
    The loop-lag watchdog (``ClashControl.event_loop_lag_watchdog``) stamps a heartbeat every
    time it wakes and registers the loop thread's id once.

``on_gc_callback()``
    Called from the existing ``gc.callbacks`` hook for EVERY collection (not only the >= 0.5 s
    ones that get logged). Keeps an O(1) ring buffer so a stall can be classified GC / NON-GC at
    the moment it is logged (``gc_overlap()``).

``StallSampler`` / ``start_stall_sampler()``
    A daemon THREAD (not an asyncio task — a blocked loop cannot run tasks) that watches the
    heartbeat. When the loop has not beaten for ``after_s`` seconds it logs ONE ``[LOOP-STALL]``
    record with the loop thread's current stack (innermost 20 frames, no locals, no argument
    values), the running asyncio task and the update-cycle phase. A second sample is taken if the
    same stall reaches 3x the threshold, which shows whether the loop is stuck in one place.
    Stalls that are really a GC pause get a one-line record instead of a (meaningless) stack.
    Capped per hour so a pathological day cannot flood the log.

Why a thread works for Class B: a loop stuck in synchronous Python code or in a SQLite call still
lets other threads run (CPython rotates the GIL every 5 ms; sqlite3 releases it while a query
runs). Only the garbage collector (and a long C call that holds the GIL) stops the sampler too,
and for the collector the ring buffer already says so.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import os
import sys
import threading
import time
from typing import Any, Callable, Deque, List, Optional, Tuple

#: Repo root, to print repo-relative paths in stack samples.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: Innermost frames kept per stack sample.
STACK_FRAMES = 20

# ---------------------------------------------------------------------------------------------
# Heartbeat + loop thread id (written by the watchdog task, read by the sampler thread)
# ---------------------------------------------------------------------------------------------

_heartbeat: float = time.monotonic()
_loop_thread_id: Optional[int] = None


def beat() -> None:
    """Stamp 'the event loop just ran'. Called by the watchdog on every wake-up."""
    global _heartbeat
    _heartbeat = time.monotonic()


def get_heartbeat() -> float:
    return _heartbeat


def register_loop_thread() -> None:
    """Remember which thread runs the event loop (call from inside the loop)."""
    global _loop_thread_id, _heartbeat
    _loop_thread_id = threading.get_ident()
    _heartbeat = time.monotonic()


def get_loop_thread_id() -> Optional[int]:
    return _loop_thread_id


# ---------------------------------------------------------------------------------------------
# GC ring buffer (every collection, O(1) per event)
# ---------------------------------------------------------------------------------------------

#: (start_monotonic, end_monotonic, generation) of the most recent collections.
_gc_ring: Deque[Tuple[float, float, int]] = collections.deque(maxlen=128)
#: (start_monotonic, generation) of a collection that has started and not finished, else None.
_gc_active: Optional[Tuple[float, int]] = None


def on_gc_callback(phase: str, info: dict) -> None:  # type: ignore[type-arg]
    """``gc.callbacks`` entry point. Must stay tiny and must never raise (it runs inside GC)."""
    global _gc_active
    try:
        if phase == "start":
            _gc_active = (time.monotonic(), int(info.get("generation", -1)))
        else:
            active, _gc_active = _gc_active, None
            if active is not None:
                _gc_ring.append((active[0], time.monotonic(), active[1]))
    except Exception:  # pragma: no cover - defensive, a gc callback must not raise
        pass


def gc_overlap(since: float, now: Optional[float] = None) -> Tuple[float, int]:
    """Seconds of garbage collection inside ``[since, now]`` and the generation that contributed
    most of it (-1 if none). Includes a collection that is still running."""
    if now is None:
        now = time.monotonic()
    total = 0.0
    per_gen: dict[int, float] = {}
    events: List[Tuple[float, float, int]] = list(tuple(_gc_ring))
    active = _gc_active
    if active is not None:
        events.append((active[0], now, active[1]))
    for start, end, gen in events:
        overlap = min(end, now) - max(start, since)
        if overlap > 0:
            total += overlap
            per_gen[gen] = per_gen.get(gen, 0.0) + overlap
    gen_main = max(per_gen, key=lambda g: per_gen[g]) if per_gen else -1
    return total, gen_main


#: A stall counts as "GC" when collections cover at least this share of it.
GC_SHARE = 0.7


def classify_stall(lag: float, since: float, now: Optional[float] = None) -> Tuple[float, int, bool]:
    """(gc_seconds, main_generation, is_gc) for a stall of ``lag`` seconds that began at ``since``."""
    gc_s, gen = gc_overlap(since, now)
    return gc_s, gen, gc_s >= GC_SHARE * lag


# ---------------------------------------------------------------------------------------------
# Stack formatting
# ---------------------------------------------------------------------------------------------

def _short_path(path: str) -> str:
    norm = path.replace("\\", "/")
    root = _REPO_ROOT.replace("\\", "/").rstrip("/") + "/"
    if norm.startswith(root):
        return norm[len(root):]
    parts = [p for p in norm.split("/") if p]
    return ".../" + "/".join(parts[-2:])


def format_stack(frame: Any, limit: int = STACK_FRAMES) -> List[str]:
    """``file:line function`` for the ``limit`` innermost frames, innermost LAST.

    Deliberately no source lines, locals or argument values: stack samples go to the log file and
    could otherwise carry user data.
    """
    out: List[str] = []
    f = frame
    while f is not None and len(out) < limit:
        code = f.f_code
        out.append(f"{_short_path(code.co_filename)}:{f.f_lineno} {code.co_name}")
        f = f.f_back
    out.reverse()
    return out


def _current_task_info(loop: Optional[asyncio.AbstractEventLoop]) -> str:
    """Best effort ``task=<name> coro=<qualname>`` of the task the loop is running. The lookup
    is a read-only peek from another thread; on any problem it just says 'unknown'."""
    try:
        if loop is None:
            return "task=unknown"
        task = asyncio.current_task(loop)
        if task is None:
            return "task=none (loop is outside a task step)"
        coro = task.get_coro()
        qual = getattr(coro, "__qualname__", None) or type(coro).__name__
        return f"task={task.get_name()} coro={qual}"
    except Exception:
        return "task=unknown"


# ---------------------------------------------------------------------------------------------
# The sampler
# ---------------------------------------------------------------------------------------------

class StallSampler:
    """Decides, from the loop heartbeat, when to log a ``[LOOP-STALL]`` record.

    ``poll(now)`` is called every ~250 ms by the sampler thread; it is a plain method so the
    unit tests can drive it with a fake clock. All dependencies are injected for the same reason.
    """

    def __init__(
        self,
        *,
        after_s: float = 2.0,
        max_per_hour: int = 20,
        get_heartbeat: Callable[[], float] = get_heartbeat,
        get_thread_id: Callable[[], Optional[int]] = get_loop_thread_id,
        get_phase: Optional[Callable[[], str]] = None,
        get_loop: Optional[Callable[[], Optional[asyncio.AbstractEventLoop]]] = None,
        get_frames: Callable[[], dict] = sys._current_frames,  # type: ignore[type-arg]
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.after_s = max(0.05, float(after_s))
        self.max_per_hour = int(max_per_hour)
        self._get_heartbeat = get_heartbeat
        self._get_thread_id = get_thread_id
        self._get_phase = get_phase or _default_phase
        self._get_loop = get_loop
        self._get_frames = get_frames
        self._log = logger or logging.getLogger()
        self._stall_beat: Optional[float] = None  # heartbeat value that identifies the current stall
        self._samples_this_stall = 0
        self._emitted: Deque[float] = collections.deque()
        self._cap_notified = False

    # -- helpers ------------------------------------------------------------------------------
    def _under_cap(self, now: float) -> bool:
        while self._emitted and now - self._emitted[0] > 3600.0:
            self._emitted.popleft()
        return len(self._emitted) < self.max_per_hour

    def _sample(self, now: float, beat: float, age: float) -> None:
        """Log one record for the stall that began at ``beat``."""
        gc_s, gen, is_gc = classify_stall(age, beat, now)
        phase = self._get_phase()
        if is_gc:
            # The collector held the GIL; a stack taken afterwards says nothing. One short line.
            self._log.info(
                "[LOOP-STALL] loop blocked %.1fs, %.1fs of it in gen-%d garbage collection "
                "(phase=%s) — no stack sampled", age, gc_s, gen, phase,
            )
            return
        if not self._under_cap(now):
            if not self._cap_notified:
                self._cap_notified = True
                self._log.info(
                    "[LOOP-STALL] stack samples capped at %d/hour — further stalls are counted by "
                    "[LOOP-LAG] only", self.max_per_hour,
                )
            return
        self._cap_notified = False
        tid = self._get_thread_id()
        frame = self._get_frames().get(tid) if tid is not None else None
        if frame is None:
            self._log.warning("[LOOP-STALL] loop blocked %.1fs (phase=%s) — loop thread frame not available", age, phase)
        else:
            loop = self._get_loop() if self._get_loop else None
            self._log.warning(
                "[LOOP-STALL] loop blocked %.1fs (%s, phase=%s, gc=%.1fs, sample %d) stack (innermost last):\n%s",
                age, _current_task_info(loop), phase, gc_s, self._samples_this_stall + 1,
                "\n".join("  " + line for line in format_stack(frame)),
            )
        self._emitted.append(now)

    # -- public -------------------------------------------------------------------------------
    def poll(self, now: Optional[float] = None) -> None:
        """One check of the heartbeat. Never raises."""
        try:
            if now is None:
                now = time.monotonic()
            beat = self._get_heartbeat()
            age = now - beat
            if age < self.after_s:
                self._stall_beat = None
                self._samples_this_stall = 0
                return
            if self._stall_beat != beat:  # a new stall
                self._stall_beat = beat
                self._samples_this_stall = 0
            if self._samples_this_stall == 0:
                self._sample(now, beat, age)
                self._samples_this_stall = 1
            elif self._samples_this_stall == 1 and age >= 3 * self.after_s:
                self._sample(now, beat, age)
                self._samples_this_stall = 2
        except Exception as exc:  # pragma: no cover - diagnostics must not raise
            logging.debug("[LOOP-STALL] sampler poll failed: %s", exc)


def _default_phase() -> str:
    """The running cycle phase, plus ``+nightly-maintenance`` while the nightly routine runs
    (it overlaps update cycles, so it cannot own the phase label itself).

    Returns:
        The phase label, or ``"unknown"`` if QBcore cannot be read.
    """
    try:
        import QBcore
        phase = str(getattr(QBcore, "current_cycle_phase", "unknown"))
        routine_idle = getattr(QBcore, "nightly_routine_idle_event", None)
        if routine_idle is not None and not routine_idle.is_set():
            phase += "+nightly-maintenance"
        return phase
    except Exception:
        return "unknown"


_sampler_thread: Optional[threading.Thread] = None
_sampler_stop = threading.Event()


def start_stall_sampler(
    *,
    after_s: float = 2.0,
    max_per_hour: int = 20,
    loop: Optional[asyncio.AbstractEventLoop] = None,
    interval_s: float = 0.25,
    sampler: Optional[StallSampler] = None,
) -> Optional[threading.Thread]:
    """Start the sampler thread (idempotent). Returns the thread, or None if already running."""
    global _sampler_thread
    if _sampler_thread is not None and _sampler_thread.is_alive():
        return None
    s = sampler or StallSampler(after_s=after_s, max_per_hour=max_per_hour, get_loop=lambda: loop)
    _sampler_stop.clear()

    def _run() -> None:
        while not _sampler_stop.wait(interval_s):
            s.poll()

    _sampler_thread = threading.Thread(target=_run, name="loop-stall-sampler", daemon=True)
    _sampler_thread.start()
    logging.info(
        "[LOOP-STALL] Stack sampler started (after %.1fs, max %d/hour)", s.after_s, s.max_per_hour,
    )
    return _sampler_thread


def stop_stall_sampler() -> None:
    """Stop the sampler thread (tests / shutdown)."""
    global _sampler_thread
    _sampler_stop.set()
    t, _sampler_thread = _sampler_thread, None
    if t is not None and t.is_alive():
        t.join(timeout=2.0)
