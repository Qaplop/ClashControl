# Tracker #0163 — Event-loop stalls: analysis and instrumentation design

Status: analysis done (2026-12-12, Opus 5.5); instrumentation implemented in Build 217 (commit
`d6a486b`, sections 3-4); first PROD evidence evaluated 2026-12-13 -> **section 6**. Finding B (NON-GC stalls) fixed in
Build 218; GC fixes (F2/F3) not started.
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
  This was established before (tracker #0106, [clashcontrol/docs/PERFORMANCE_TUNING.md](../clashcontrol/docs/PERFORMANCE_TUNING.md), the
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
  [clashcontrol/docs/PERFORMANCE_TUNING.md](../clashcontrol/docs/PERFORMANCE_TUNING.md) describing the new tags and how to read them.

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
  [PERFORMANCE_TUNING.md](../clashcontrol/docs/PERFORMANCE_TUNING.md) first — earlier attempts (disabling the collector, per-cycle
  `gc.collect(1)`, nightly re-freeze) each caused a regression that is documented there.
- **F4 (whatever I1 finds for Class B):** move that work to `to_thread`, chunk it, or yield.

Do not: disable automatic GC, add periodic `gc.freeze()` of transient data, or run deliberate
full collections in the sleep window — all three were tried and reverted (see `[GC-POLICY]`).

---

## 6. PROD evidence after Build 217 (evaluated 2026-12-13, Opus 5.5)

Window: PROD log from the Build 217 start `2026-12-12 18:10` to `2026-12-13 08:38` (~14.5 h, one
owner-initiated restart at 08:36 via `/admin` maintenance + SIGTERM, still build 217). Instrumentation
landed cleanly: 0 `[ERROR]` lines, sampler started at both startups, every stall line classified
(test case 560 passed). Fridays to Mondays are raid weekends; this window is a **Saturday/Sunday**, so the
raid-update phase was active in every cycle — re-check the role-sync numbers on a Tue-Thu (see 6.4).

### 6.1 Numbers

| Stall class (`[LOOP-LAG]`) | count | of those >= 2 s |
|---|---|---|
| GC (>= 70 % inside collections) | 111 | 9 |
| NON-GC | 431 | 4 |

`[LOOP-STALL]` records: 6 GC one-liners, 1 NON-GC stack. Gauges and census present (values in 6.3).

### 6.2 Finding A: every stall of 3 s or more is an automatic gen-2 GC — and the pause grows with uptime

All 9 stalls >= 2 s classified GC are `[GC-AUTO]` gen-2 collections, about one every 1.5-2 h:

| time | pause | collected |
|---|---|---|
| 12-12 19:47 | 4.99 s | 1,394,155 |
| 12-12 21:27 | 6.01 s | 1,307,918 |
| 12-12 23:07 | 5.27 s | 1,043,979 |
| 12-13 01:02 | 4.33 s | 735,628 |
| 12-13 02:52 | 5.02 s | 895,253 |
| 12-13 04:15 | 5.31 s | 1,020,772 (nightly GC refresh, see note) |
| 12-13 05:45 | 6.85 s | 1,302,608 |
| 12-13 07:11 | 8.19 s | 1,816,061 |
| 12-13 08:31 | 8.61 s | 1,869,321 |

* These are the stalls that miss Discord's 3 s ACK deadline. Their phase is whatever was running
  (`phase1-fetch`, `war-notifications`) — the trigger is allocation volume, not one call site.
* **`collected` is large (0.7-1.9 M objects per pass).** A gen-2 pass is not only walking a big live set;
  it is also reclaiming ~1-2 M *cyclic garbage* objects that survived two younger generations. That garbage
  is promoted cycle work (war objects, API payload graphs) — so F3 (less young-generation garbage that
  reaches gen-2) and F2 (smaller live set) both apply; which dominates is the open question for the fix.
* The pause rose from ~5 s to 8.6 s between 05:45 and 08:31 *after* the nightly refresh at 04:15 —
  morning cycles carry more war data (more active wars: `[NOTIFY-TIMING] active_wars` went
  3,312 at 23:07 -> 5,197 at 02:52 -> 8,353 at 08:31). Pause length tracks active-war volume.
* Note: the 04:15 line during the nightly GC refresh is labelled `[GC-AUTO] Automatic` although it is
  the deliberate refresh (pre-existing labelling issue, low priority). The nightly `gc.collect` pair
  (7.4 s total) also runs after commands were already unblocked (see changelog 2026-12-12 (3)).

### 6.3 Heap composition (first `[HEAP-CENSUS]`, 12-13 04:15, right after the nightly full collection)

1,695,960 live unfrozen tracked objects (701,256 more are frozen from startup), census 3.50 s:
`dict` 975,559 · `list` 536,239 · `generator` 40,520 · `coc.ClanWarMember` 35,430 · `coc.WarAttack` 31,969 ·
`function` 13,934 · `tuple` 10,585 · ... · `coc.WarClan` 2,000 · `coc.ClanWarLeagueClan` 1,594.

`[MEM-GAUGES]` (stable between 12-12 18:17 and 12-13 08:38 — no visible growth over 14 h):
`clan_history=32/29050 history_cache=43/2175 league_war_cache=1000 league_group_cache=52 player_cache=0
clan_name_cache=550293 clan_dt_cache=161469`.

Leads (not yet verified — do this first when starting the fix):
* **`clan_name_cache` = 550k entries, each a dict** (`get_all_clans_dict()`), and the census counts 976k
  live dicts. If those entries are created after the startup `gc.freeze()` (new clans discovered at
  runtime, or a reload replacing the dict), they are walked by every gen-2 pass. Check: how many of its
  values are frozen vs not (`gc.is_tracked` + compare ids against a freeze-time snapshot is not available;
  simplest is a one-off `/admin Memory Profile` run of `[RETENTION]` or a DEV census before/after
  `CACHE.clan_name_cache = {}`). If they are live, converting values to tuples of atomics (untracked by GC)
  or a `__slots__` record would remove them from every full collection (F2).
* `clan_dt_cache` 161k entries hold `(str, datetime)` tuples — tuples of atomics are untracked once
  checked, so probably cheap; verify the same way.
* `clan_history` 29k rows (32 clans) and `history_cache` 2k rows are small; the F1 premise
  (`clan_history` growth) is **not** supported by 14 h of data. Keep F1's to_thread part only if the
  Class-B stacks ever show `get_clan_history`.
* `coc.ClanWarMember`/`WarAttack` (~67k) + `league_war_cache=1000` match `[GC-ATTRIBUTION]`
  (CWL caches hold ~220k objects = 9.2 % of the live set).
* The second census (night of 12-13 -> 12-14) adds the per-type deltas — read those before deciding.

### 6.4 Finding B: the NON-GC stalls are the UNASSIGNED-pool scan after each clan fetch (corrected 2026-12-13)

**First reading (wrong, kept for the record):** the stalls were attributed to the per-clan role sync,
because

* all **143 of 143** NON-GC stalls >= 1 s (139 at 1-2 s, 4 at >= 2 s) have a
  `[ROLE-SYNC] Clan ... synced N user(s)` line within +-5 log lines (168 of the 288 at 0.5-1 s do),
  ~10 per hour, about one per update cycle; and
* the only NON-GC stack (12-13 03:02:58, 2.1 s, `phase=raid-update`, gc=0.0 s) was in role sync:
  ```
  task=Task-184372 coro=sync_roles_for_clan_members.<locals>._sync_one
    clashcontrol/guild_role_manager.py:567 assign_role_to_member   (`if role in member.roles:`)
    discord/member.py:585 roles
    discord/role.py:255 __lt__
  ```

**Why that was wrong:** reading the whole role-sync path (`sync_roles_for_clan_members` ->
`sync_roles_for_user` -> `_get_highest_coc_role_for_user` / `_get_clan_tags_for_user` /
`get_guild_guest_clan_tags` / `assign|remove_role_from_member`) shows only per-user work over a handful
of accounts and roles — milliseconds per cycle, not seconds. Role sync is merely scheduled
(`coc_cache._schedule_role_sync_for_clan`) right AFTER the real culprit, for the same clans, so it runs
inside the same blocked event-loop iteration and its log lines land next to every stall. **A stack sample
shows where the loop is at the sample moment, not what consumed the time before it.**

**Actual cause:** `coc_cache._update_player_info_in_user_accounts_locked()` runs after every subscribed
clan's fetch. For each clan member that the DB says is owned by someone, it located that member's dict
with `next(p for p in user_data["players"] if p["player_tag"] == tag)`. For owner `"UNASSIGNED"` that
list is the whole unlinked-player pool — **8,295 of 8,647 `user_players` rows** (PROD backup
2026-12-12) — so each clan cost ~50 x up to 8k comparisons with no `await` in between, and the clans
fetched concurrently in one cycle ran back to back in one loop iteration. Measured with the real pool
data on DEV (i9): **0.238 s for the 40 largest clans** with the linear scan vs **0.0007 s** with a tag
index; PROD (server-machine, ~5-8x slower) -> ~1.2-1.9 s, matching the observed 1-2 s once per cycle. The pool
only grows (5,794 rows in 2026-09), so the stall would have kept growing.

**Fixed in Build 218 (2026-12-13):** a per-call, per-owner `tag -> player` index built lazily
(one pass over each owner's list per call; first match wins, as with `next()`). Tests in
`tests/unit/test_coc_cache_coverage.py::TestUpdatePlayerInfoDbIndexed` (5,000-player pool correctness,
first-match semantics, and a guard that the owner list is walked once per call — 50 times before the fix).

**Verify on PROD after deploy:** NON-GC `[LOOP-LAG]` stalls >= 1 s should drop from ~10/hour to near 0;
the `[ROLE-SYNC]` correlation should disappear. If 1-2 s NON-GC stalls remain, lower
`LOOP_STALL_STACK_AFTER_S` to 1.0 for a few hours to get stacks of them.

**Related, not a stall:** every UNASSIGNED change also rewrites the whole pool via
`persist_user("UNASSIGNED")` (delete + re-insert of ~8.3k rows, in the DB thread) -> tracker **#0166**.

### 6.5 What this changes in section 5

* **F4 (Finding B) is done** — not the role-sync rework first proposed here, but the UNASSIGNED-scan
  index in `_update_player_info_in_user_accounts_locked` (Build 218, see 6.4). The role-sync ideas
  (computing `member.roles` once per user, yielding per user) are not needed unless new stacks show
  role sync itself.
* **F2/F3 are the lever for the >= 3 s stalls (Finding A).** Decide after the second census:
  if `dict` counts are dominated by `clan_name_cache`, F2 (untracked values) first; if the live set is
  stable and `collected` keeps growing with active wars, the cycle's war-object garbage is the target
  (`release_war_object()` coverage, `temp_war_*` lifetimes — `temp_war_objects` peaked at 12,594 at 08:31).
* F1 (`clan_history`) moves to "only if evidence appears".
* Unchanged: do not disable automatic GC, re-freeze, or schedule full collections (see `[GC-POLICY]`).

### 6.6 Still open

* Test cases 561 (stack format — one real NON-GC stack so far) and 562 (census deltas need the second
  night) stay open.
* The 22.7 s stall of 2026-12-08 has not recurred; no explanation yet.
* RSS 2.2 GB at 08:31 (`[CYCLE-END]`); the earlier 1.6 -> 3.5 GB growth needs a longer window.

### 6.7 Finding B fix validated on PROD (2026-12-13 evening)

PROD Build 225 (contains the Build 218 fix), 12:23:55-19:26:58, 7.0 h without a restart:

* **0 NON-GC stalls >= 1 s** (Build 217: ~10/h). NON-GC stalls of 0.5-1 s: 63 (~9/h, Build 217 ~20/h).
  Test case 563 passed. `[USER-ACCOUNTS-UPDATE]` still active (26 departed, 8 newly tracked), 0 ERROR.
* Finding A unchanged: 69 GC stalls, 5 of them >= 3 s, all automatic gen-2, one every ~1.5 h
  (13:40 6.8 s, 15:10 5.9 s, 16:21 7.2 s, 17:46 5.7 s, 19:06 6.1 s). F2/F3 decision after tonight's
  second census (test case 562).
* Test case 561: the stack format is confirmed (one sample, 12-13 03:02:58), but 3 NON-GC stalls of
  2.00-2.06 s got no sample. The sampler polls every 250 ms against a 2.0 s heartbeat age, so a stall
  that ends just past 2 s can fall between two polls. Left open for the owner (accept, or reword the
  case to stalls of 2.5 s or more); with Finding B fixed, new NON-GC samples are unlikely.

