# Tracker #0163 — Event-loop stalls: analysis and instrumentation design

Status: analysis done (2026-12-12, Opus 5.5); instrumentation **not yet implemented**.
Priority context: Discord command responsiveness is priority 1 for performance work.
Implementer: follow this plan section by section; do not start the "fix candidates" (section 5)
before the instrumentation has produced PROD evidence and the owner has agreed on a fix.

---

## 1. Evidence (PROD log, 2026-12-07 00:00 → 2026-12-12 17:16, ~5.7 days)

Measured with a throw-away correlation script over `data/logs/clashcontrol.log*` (the PROD logs
copied to DEV). Existing log lines used: `[LOOP-LAG] Event loop stalled N s` (watchdog,
`ClashControl.event_loop_lag_watchdog`, 100 ms probe) and `[GC-AUTO] Automatic gen-N collection
paused the process for N s` (`ClashControl._log_slow_gc`, gc.callbacks, logs pauses >= 0.5 s).

| stall length | count | per day |
|---|---|---|
| 0.5-2 s | 4,965 | ~870 |
| 2-3 s | 263 | ~46 |
| 3-5 s | 102 | ~18 |
| 5-10 s | 125 | ~22 |
| >= 10 s | 25 | ~4 |

**Class A — automatic garbage collection (dominant).**
- 424 of 515 stalls >= 2 s, and 139 of 150 stalls >= 5 s, are fully covered by `[GC-AUTO]` pauses
  logged inside the stall window (a gen-1 pause of ~1.5-2 s is usually followed immediately by a
  gen-2 pause; the stall is their sum).
- gen-2 pauses: 205 in 5.7 days (~36/day), median 5.8 s, p95 11.3 s, max 14.7 s.
  gen-1 pauses >= 0.5 s: 2,073 (~360/day), median 1.5 s, max 3.3 s.
- They cluster right after `Clan updates complete ... CoC API calls: N` / `[RAID-UPDATE-TIMING]`,
  i.e. at the end of Phase 1, when the cycle's allocation burst triggers the collector.
- **gen-2 pause length grows with uptime**, in step with the Python heap:

  | day (uptime since the 12-07 21:40 restart) | gen-2 median | gen-2 max | last `py_blocks` gauge |
  |---|---|---|---|
  | 12-07 (day 0) | 4.2 s | 6.1 s | 11.0 M |
  | 12-08 | 6.6 s | 7.8 s | 15.2 M |
  | 12-09 | 5.1 s | 6.2 s | 12.0 M |
  | 12-10 | 7.5 s | 9.8 s | 19.3 M |
  | 12-11 (day 4) | 10.9 s | 14.7 s | 20.2 M |

  The nightly full sweep reports the live, unfrozen tracked set: 5,570,921 objects on 12-12 04:20
  (day 4.5) vs 2,307,178 at 16:31 the same day (a few hours after a restart). Process RSS went
  1.6 → 3.5 GB over the same uptime. A gen-2 collection walks every unfrozen tracked object, so its
  pause is proportional to that live set. **The GC is not misbehaving; something keeps growing the
  long-lived heap, and every full collection pays for walking it.**
- Thresholds in force: `(50000, 30, 10)` (`CONFIG.gc_threshold0/1`), ~708k startup objects frozen
  (`[GC-FREEZE]`). Python 3.14.10 still uses the classic 3-generation collector (checked: 3 entries
  in `gc.get_stats()`, `gc.get_threshold()` has 3 values; the incremental GC did not ship).
- GC holds the GIL for the whole pause, so nothing in the process (event loop, `to_thread`
  workers, the discord.py heartbeat) runs during it. `asyncio.to_thread` does not help.
  This was established before (tracker #0106, `clashcontrol/docs/PERFORMANCE_TUNING.md`, the
  `[GC-POLICY]` comment block in `ClashControl.py`); the new finding is the uptime growth.

**Class B — non-GC stalls (rare, longest, cause unknown).**
- 11 stalls >= 5 s with no GC pause in their window (~2/day), including the worst one:
  22.7 s on 2026-12-08 12:37, which made an autocomplete response fail ("Broken pipe", the only
  user-visible error in the window, `[DEFER] Interaction expired before defer` for two /list calls).
- Two clusters on 12-08: 12:36:50-12:37:30 (0.6, 1.6, 5.7, 6.9, 22.7 s) during Phase 1, and
  12:48:36-12:49:46 (1.3, 5.6, 9.8, 5.6, 5.6, 5.6 s) **during the sleep phase** — repeated
  near-identical 5.6 s stalls with no cycle work running, which points at a periodic background
  job or a command doing a fixed amount of synchronous work. Both clusters overlap `/list`
  commands from one user, but the timeline does not prove the command is the cause.
- The logs cannot tell what the loop was doing. **That is the gap the instrumentation must close.**
- One concrete suspect found by code reading (unconfirmed for these stalls):
  `CacheManager.get_clan_history()` (`clashcontrol/cache_manager.py`) runs
  `db_manager.get_clan_attack_history_sync()` **synchronously on the event loop** on a cache miss.
  That is an aggregate over `main.war_attacks UNION ALL history.war_attacks` for one clan (the
  history table has ~187 M rows). It is called inline from async code: `/list PLAYERS`
  (`QBdiscordcmds.py`), `get_player_list()` → `_gather_players_from_cache()` /
  `_calculate_activity_score()` (`clashcontrol/QBdiscocmdshelper.py`, used by registration UI,
  clan management, notifications), and `_load_history_filtered()` (`QBhelperfunctions.py`).
  It also caches the full result in `CACHE.clan_history` with no size bound and no TTL — which
  makes it a candidate for Class A's heap growth as well.

**Class C — residual 2-5 s stalls** where GC explains roughly half (e.g. 1.8 s of 3.6 s). Either
a second collection below the 0.5 s logging threshold or extra loop work; low priority.

---

## 2. Questions the instrumentation must answer

1. Class B: **what code is the event-loop thread executing** during a non-GC stall (stack and
   asyncio task name), and which cycle phase / command was active?
2. Class A: **what is the long-lived heap made of, and what grows** with uptime (by type and by
   known cache)?
3. For every stall: **GC or not GC**, decided at the moment it is logged, so the daily summary can
   count the two classes without a correlation script.

Non-goals: no behaviour change, no GC policy change, no fix in this step.

---

## 3. Instrumentation design

All new output uses existing tag conventions (`[LOOP-LAG]`, `[GC-...]`, `[MEM-GAUGES]`). Every
component must be cheap (no full heap walk outside the nightly window), must never raise into the
bot (wrap in try/except, log at DEBUG on failure), and must be switchable off via config.
Config: add to `clashcontrol/config.py` (`BotConfig` + env parsing, same style as the GC settings):

| env var | default | meaning |
|---|---|---|
| `LOOP_STALL_STACKS` | `1` | enable I1 (stack sampler) |
| `LOOP_STALL_STACK_AFTER_S` | `2.0` | heartbeat age that triggers the first stack sample |
| `LOOP_STALL_STACK_MAX_PER_HOUR` | `20` | cap on stack dumps (log-volume guard) |
| `HEAP_CENSUS_NIGHTLY` | `1` | enable I3 |

### I1 — Stall stack sampler (answers Q1) — the core piece

A **daemon thread** (not an asyncio task) that watches a heartbeat stamped by the event loop.

- Heartbeat: extend `event_loop_lag_watchdog()` to store `time.monotonic()` in a module-level
  variable (e.g. `_loop_heartbeat`) on every wake-up, and to record `threading.get_ident()` of the
  loop thread once at start (`_loop_thread_id`).
- Sampler thread (`threading.Thread(daemon=True, name="loop-stall-sampler")`), started next to the
  watchdog in the startup code where `event_loop_lag_watchdog()` is scheduled:
  - wakes every 250 ms; `age = monotonic() - _loop_heartbeat`;
  - when `age >= LOOP_STALL_STACK_AFTER_S` and no sample was taken for this stall yet: take a
    sample; take a **second** sample if the same stall reaches `age >= 3 x threshold` (shows
    whether the loop is stuck in one place or moving); reset when the heartbeat advances;
  - a sample = `sys._current_frames()[_loop_thread_id]` formatted with `traceback.extract_stack`,
    **innermost 20 frames**, each as `file:line function` (repo-relative paths, no locals, no
    argument values: they could contain user data);
  - plus the running asyncio task: `asyncio.tasks._current_tasks.get(loop)` → `task.get_name()` and
    `task.get_coro().__qualname__` (private API, read-only, best effort, wrapped in try/except);
  - plus the GC state: whether a collection is in progress (see I2) — if it is, log a one-line
    `[LOOP-STALL] ... during gen-N GC` **instead of** a stack (the stack is meaningless then; the
    sampler usually cannot even run until the collection ends, because GC holds the GIL);
  - log as one WARNING record: `[LOOP-STALL] loop blocked 2.3s (task=<name> coro=<qualname>,
    phase=<phase>) stack (innermost last):` followed by the frames, one per line;
  - respect `LOOP_STALL_STACK_MAX_PER_HOUR`; when the cap is hit, log one INFO line saying so.
- Why a Python thread works for Class B: a loop blocked in synchronous Python code or in a SQLite
  call still lets other threads run (CPython switches the GIL every 5 ms; sqlite3 releases it
  during query execution). Only GC prevents it — and GC is already identified by `[GC-AUTO]`.
- Considered and rejected: `faulthandler.dump_traceback_later` (C-level, works even during GC, but
  writes all threads' raw stacks to a separate file without timestamps or task names, and only one
  pending timer per process — would need re-arming from the loop every 100 ms).

### I2 — Classify every stall at the source (answers Q3)

- In `_log_slow_gc` (the gc callback): keep `_gc_in_progress` (generation or None) and a short
  ring buffer (e.g. `collections.deque(maxlen=32)`) of finished collections `(end_monotonic,
  generation, duration)` — **for all collections**, not only the >= 0.5 s ones that are logged.
  Must stay O(1) and allocation-light: it runs inside every collection.
- In `event_loop_lag_watchdog()`, when logging a stall > `warn_threshold`: sum the GC durations
  that ended within `[now - lag - 0.2 s, now]` and append to the existing message, e.g.
  `[LOOP-LAG] Event loop stalled 9.80s — ... (ACK deadline is 3s); gc=0.00s → NON-GC` or
  `...; gc=11.60s (gen-2) → GC`. Rule: `GC` if gc >= 0.7 x lag, else `NON-GC`.
  Keep the existing prefix and wording so existing tests and the daily summary keep matching.
- Extend the 300 s `[LOOP-LAG] Last 300s: ...` summary with `gc_stalls=N non_gc_stalls=M`.
- `clashcontrol/daily_log_summary.py`: count `[LOOP-LAG]` WARNINGs split into GC / NON-GC
  (and `[LOOP-STALL]` samples) so the daily summary shows the two classes directly.

### I3 — Heap census in the nightly window (answers Q2, part 1)

In `run_nightly_maintenance_routine()` (`ClashControl.py`), right after the existing
`[GC-ATTRIBUTION]` block (commands are blocked there, and the full sweep just ran, so what is left
is genuinely live), inside the same `asyncio.to_thread` helper:

- `objs = gc.get_objects()` (unfrozen tracked objects only — the startup freeze is excluded by
  design, which is exactly the set a gen-2 collection walks);
- `Counter(type(o).__qualname__ ...)` → log the **top 20 types by count**:
  `[HEAP-CENSUS] 5,570,921 live tracked objects (unfrozen). Top types: dict=2,104,331, list=…,
  coc.war_attack.WarAttack=…, …` (one line, plus a second line with the delta vs the previous
  night if a previous census exists in memory);
- `del objs` immediately; measure and log the census duration (expected 1-3 s at 5 M objects).

### I4 — Cache size gauges per cycle (answers Q2, part 2)

Extend `format_mem_gauges()` (the per-cycle `[MEM-GAUGES]` line, called in `ClashControl.py`)
with the sizes of the long-lived caches that are NOT frozen and can grow without bound, cheaply
(len() only, no deep sizing):

- `clan_history=<clans>/<rows>` — `len(CACHE.clan_history)` and the sum of `len()` of its lists
  (the prime suspect, see Class B);
- `history_cache=<entries>/<rows>` — `CACHE.history_cache` (filtered history results,
  `QBhelperfunctions._load_history_filtered`);
- any other dict on CACHE that holds per-clan / per-player data loaded on demand (the implementer
  should grep `cache_manager.py` for `self.<name>: Dict` attributes initialised empty in `__init__`
  and include those that are filled lazily and never evicted; list them in the changelog entry).

Do not add a "live objects" gauge from `gc.get_count()`: those are allocation counters since the
last collection, not a live count. The nightly census (I3) is the authoritative live count.

### I5 — Cycle phase marker (supports I1)

`QBcore.current_cycle_phase: str` (default `"idle"`), set at the existing phase boundaries of the
update cycle in `periodic_main()` / the cycle code (`"phase1-clan-updates"`, `"raid-update"`,
`"cwl-sweep"`, `"post-cycle"`, `"sleep"`, `"nightly-maintenance"` …; use the names the existing
`[...-TIMING]` log lines already use). I1 includes it in every `[LOOP-STALL]` line. Plain string
assignment, no locking needed.

---

## 4. Tests, rollout, evaluation

Tests (unit, `.\run_tests.ps1 -Changed` while iterating, full run before commit):
- I1: start the sampler against a loop whose thread blocks in a known function
  (`time.sleep` inside a sync helper called from a coroutine) for > threshold → exactly one
  `[LOOP-STALL]` record containing that function name and the task name; a second record only past
  3 x threshold; none when the heartbeat keeps advancing; the per-hour cap is respected; the
  sampler never raises when `sys._current_frames()` lacks the thread id. Use small thresholds
  (0.2 s) so the test stays fast, and stop the thread in teardown (parallel-safe, see the playbook).
- I2: feed synthetic GC ring-buffer entries and assert the GC / NON-GC classification and the new
  message suffix; keep `tests/unit/test_loop_lag_levels.py` passing (extend it).
- I3: run the census helper on a small synthetic heap; assert format and that it never raises.
- I4: `format_mem_gauges()` with a fake CACHE containing the new caches.
- Changelog entry, `BOT_BUILD` bump, docs: add a short "Stall diagnostics" section to
  `clashcontrol/docs/PERFORMANCE_TUNING.md` describing the new tags and how to read them.

Rollout: owner deploys to DEV, then PROD (never deploy Python code yourself). Let PROD run
**at least 2-3 days** without a restart, so the uptime-dependent growth shows.

Evaluation (next session, can be Sonnet 5.5):
1. Count GC vs NON-GC stalls per day (daily summary or grep of the new suffix).
2. Group `[LOOP-STALL]` samples by their innermost repo frame → the top offenders for Class B.
3. Compare `[HEAP-CENSUS]` night over night and the `[MEM-GAUGES]` cache sizes over uptime →
   which type / cache grows in step with the gen-2 pause length.
4. Post the findings as a #0163 comment and propose fixes (section 5) for the owner to choose.

---

## 5. Fix candidates (DO NOT implement yet — decide after the evidence)

- **F1 (likely, cheap):** make `get_clan_history()` miss path non-blocking (`asyncio.to_thread`
  via an async variant, with the sync callers migrated) and bound `CACHE.clan_history`
  (LRU by clan count and/or TTL; drop on cycle end). Fixes both a Class B blocking source and,
  if I4 confirms it, a Class A heap-growth source. Callers listed in section 1.
- **F2 (if I3/I4 show another growing cache):** bound or evict it; for long-lived immutable data
  prefer structures the GC does not track (tuples/strings of atomic values, or compact per-row
  tuples instead of per-row dicts) so they stop adding to every full collection.
- **F3 (if the live set is inherently large):** move the young-generation-heavy cycle work out of
  the process or tune `threshold1`/`threshold2` further; revisit the tracker #0106 trail in
  `PERFORMANCE_TUNING.md` first — earlier attempts (disabling the collector, per-cycle
  `gc.collect(1)`, nightly re-freeze) each caused a regression that is documented there.
- **F4 (whatever I1 finds for Class B):** move that work to `to_thread`, chunk it, or yield.

Do not: disable automatic GC, add periodic `gc.freeze()` of transient data, or run deliberate
full collections in the sleep window — all three were tried and reverted (see `[GC-POLICY]`).
