# Tracker #0164: where does the update cycle's time go?

**Status:** in progress. Baseline measured (§1). Build 228 (owner-approved 2026-12-13): the
`[CYCLE-PHASES]` per-phase timing line (§3 step 2) and the `simple_member()` index fix (§2).
Next: a PROD profiling run, then the ranked proposal table. No other speed-up is implemented
before the owner agrees to it (tracker scope negotiation).

Priority context: (1) Discord command responsiveness, (2) update-cycle speed (this item),
(3) everything else.

## 1. Baseline from existing PROD log lines (Builds 225/226, 2026-12-13, 89 cycles)

Derived from the boundary lines the cycle already logs (`[CYCLE-START]`, `[CATEGORIZE-TIMING]`,
`[PHASE-1]`, `[PHASE-1-CPU]`, `[PRE-SCAN-TIMING]`, `[PHASE-2-TIMING]`, `[PHASE-3]`,
`[RAID-UPDATE-TIMING]`, `[NOTIFY-TIMING]`, leaderboard start/complete, `[LB-TIMING]`,
`[CYCLE-END]`). Script: a scratch aggregator over those lines (re-creatable from this list).

| Segment | median s | p90 s | share of median cycle |
|---|---|---|---|
| Categorize 550k clans (cycle start) | 5.5 | 6.4 | 8 % |
| **Phase 1 fetch, wall** | **35.2** | 44.5 | **53 %** |
| Phase 1 fetch, CPU (all threads) | 31.0 | 40.7 | 46 % |
| Pre-scan (temp + archive dirs, ~609k archive files) | 2.4 | 2.5 | 4 % |
| Phases 1.5 / 1.6 / 2 | 0.8 | 0.9 | 1 % |
| Phase 3 file processing + DB flush | 4.2 | 4.9 | 6 % |
| Tail: Phase 3 end to raid start (silent, very constant) | 4.2 | 4.3 | 6 % |
| Raid update | 1.4 | 2.2 | 2 % |
| Raid end to notifications done | 1.0 | 3.0 | 1 % |
| Notifications to leaderboard start (role sync) | 0.9 | 1.2 | 1 % |
| **Leaderboards, total** | **6.9** | 10.0 | **10 %** |
| of which Discord post calls (`[LB-TIMING]`) | 0.6 | 6.0 | 1 % |
| **Cycle wall** | **66.7** | 76.2 | 100 % |
| Cycle CPU (all threads) | 58.8 | 67.9 | 88 % |

Phase 1 handles a median of 1,108 clans per cycle at **27.6 ms CPU per clan**.

**Reading:** the cycle is CPU-bound, not API-bound: CPU is 88 % of wall time on a 2-core host
whose event loop can use one core (GIL). Speeding the cycle up means removing CPU work; more
API concurrency or DB tuning will not help. The DB-write share is small (Phase 3: 6 %), which
matches the 2026-12-12 SQLite benchmark.

## 2. Offline measurement: `build_war_payload()` (DEV, synthetic wars, coc.py 4.0)

CPU per war, unprofiled: 50v50 2.50 ms, 30v30 1.15 ms, 15v15 0.34 ms (DEV CPU; the PROD host
is several times slower). Under cProfile, `find_best_opponent_attack()` +
`calculate_defensive_stars()` (the two O(n²) scans, PERFORMANCE_TUNING.md § "Known, not yet
fixed: simple_member()") are ~70 % of it. The 2026-09 note that `.attacks` "rebuilds its list
on every access" is mostly outdated: coc.py 4.0 caches it once non-empty, and
`prime_war_lazy_properties()` primes it. Estimated gain of the index fix: ~1-2 s CPU per PROD
cycle. Real but small: most of Phase 1's 31 s is elsewhere.

## 3. Next steps (proposed)

1. **Profile Phase 1 on PROD** with the existing switch: `PROFILE_PHASE1=2` in the environment,
   restart (owner). It writes `.prof` + top-40 `.txt` to `data/logs/` for two cycles, then
   disarms. Read PERFORMANCE_TUNING.md § "The trap" first: cProfile ranks suspects, and only
   two unprofiled cycles at matched load confirm one. It sees only the event-loop thread.
2. **Per-phase timers** (measurement only): a `[CYCLE-PHASES]` line per cycle with wall and CPU
   per phase, fed by the existing `QBcore.current_cycle_phase` transitions, plus finer phases
   for the silent stretches: the constant 4.2 s tail after Phase 3, and leaderboard building
   (6.3 s that are not Discord calls). Cheap enough to stay on in PROD.
3. With 1 and 2: the ranked proposal table (phase, median, share, top-3 candidates with gain
   and risk) for the owner. Known candidates so far:
   - `simple_member()` index fix: ~1-2 s/cycle, low risk (payload parity tests exist).
   - Categorization: 5.5 s CPU over 550k clans every cycle (9.8 µs/clan); look for work that
     can be skipped for clans with no change.
   - Leaderboards: ~6 s of non-Discord work per cycle.
   - Pre-scan: archive scan grows with the archive (609k files, 1.9 s; backlog item
     "Monitor [PRE-SCAN-TIMING]" said revisit above ~1 s).

Tooling: `clashcontrol/scripts/log_time_gaps.py --in-cycle --group --group-by to` (Build 227)
ranks the silent stretches by total time.

## 4. Build 228 (as implemented)

- `QBcore.set_cycle_phase(name, reset=False)` times each phase (wall + process CPU) and
  publishes the label for the stall sampler; `format_cycle_phases()` builds the
  `[CYCLE-PHASES]` line, logged after `[CYCLE-SUMMARY]`. New phases for the silent stretches:
  `cwl-ended-sweep` (suspected source of the constant 4.2 s tail), `role-sync`,
  `leaderboards`, `reposts`. Doc: PERFORMANCE_TUNING.md § "Per-phase cycle timing".
- `build_war_payload()`: per-side defender index replaces the two O(n²) scans; output identical
  (reference comparison test). Offline DEV CPU per 50v50 war 2.50 → 0.86 ms.
- To check on PROD: one `[CYCLE-PHASES]` line per cycle whose total is close to the
  `[CYCLE-END]` wall time; Phase 1 CPU per clan (`[PHASE-1-CPU]`) compared at matched load
  with this baseline (27.6 ms median).

## 5. Build 228 on PROD + Phase-1 profiles (2026-12-13 21:55-22:16)

Four profiled cycles (`PROFILE_PHASE1`, two restarts: 2 cold, 2 warm) and two unprofiled ones
(the second one triggered early by hand, so a partial load). 0 ERROR lines; fingerprint matches.

`[CYCLE-PHASES]` works: its total equals the `[CYCLE-END]` wall time in every cycle. Per cycle
(wall/CPU s, the six cycles): cycle-start (categorize) 5.1-8.3; phase1-fetch 11.9-32.6;
prescan 2.3-2.6; phase3 0.7-2.3; **cwl-ended-sweep 1.3-4.2** (it is the old unexplained tail);
raid 0.2-1.6; role-sync 0.7-1.5 wall / 0.2 CPU; **leaderboards 6.1-10.9 wall / 6.7-11.1 CPU**.

Phase-1 CPU per clan: profiled 40.5-42.5 ms; unprofiled 25.6 ms (848 clans) and 26.0 ms (457
clans), against the 27.6 ms baseline median. Two unprofiled cycles at a lower load than the
baseline's ~1,100 clans prove nothing yet; compare at matched load in the next log.

Profiles (two warm runs merged, 56 s busy + 6 s idle `epoll`): on Python 3.12+ cProfile
records **every thread** (it is built on `sys.monitoring`; verified on 3.14: a worker thread's
function appears, and the PROD profiles contain `save_war_object` and `thread.py(run)`), so the
profiles cover the `to_thread` work too, not only the event loop. Caller edges are unreliable
(cProfile attributes coroutine resumes to whatever ran before); cumulative times are usable.

| Cum s (2 runs) | Where | Note |
|---|---|---|
| 19.6 (35%) | `build_war_payload()` | ~1,000 wars per cycle |
| 16.9 (30%) | of which coc.py `ClanWarMember.previous_best_opponent_attack` | O(n²) per member: `max(self.defenses, key=...)` and the key calls `best_opponent_attack` → `war.get_attack()` → `get_member()` → `correct_tag()` (a regex) once per defense |
| 5.6 | coc.py `correct_tag` / `re.sub` (295k calls) | mostly from the line above |
| 3.2 | `_strptime` (43k calls) | coc.py `Timestamp.time` re-parses on every access; `build_war_payload()` reads `type` twice plus `is_cwl` (each parses 2 timestamps) and `str()`s 3 Timestamps, whose `__repr__` parses twice each |
| 3.8 | `coc_cache._schedule_role_sync_for_clan` → `clans.members_dict` (30k `Player` objects) | ~947 calls |
| 1.6 | `_thread.lock.acquire` (self time) | idle thread-pool workers waiting for work (all threads are profiled), not a loop stall |

The profiler inflates high-call-count code most (41.5 vs 25.6 ms/clan), so the 30% is an upper
bound. Offline (DEV, `bench_pbo.py`, wars with realistic `bestOpponentAttack`): 50v50 payload
1.34 ms, of which `previous_best_opponent_attack` 0.93 ms; 30v30 0.76 / 0.47 ms.

CWL-ended sweep: 5 batches × 500 groups per cycle, one `war_summary` UNION query per group still
inside the CWL window. On 2026-12-13 the DEV copy has 5,809 unended 2026-12 groups (the window
closes 14 days after the 1st, i.e. 2026-12-15), so the cost is **seasonal**: ~4 s per cycle
during the first half of each month, ~0 after. A cycle comparison across 2026-12-15 must
subtract it.

## 6. Proposals (ranked, for the owner)

1. **Own `previousBestOpponentAttack` from the per-side defender index** (`build_war_payload`):
   same result as coc.py (defenses in coc's order, i.e. attack order descending; key
   `item != best and destruction ** stars`; `max` keeps the first; empty → None), pinned by a
   reference test against coc.py's property incl. ties. Expected: the largest Phase-1 item,
   estimate 5-20% of Phase-1 CPU, measured by `[PHASE-1-CPU]` ms/clan. Risk low (payload parity
   tests + new reference test).
2. **Batch the sweep's completion query**: one `war_summary` aggregate per 500-group page
   (`clan_tag IN (all tags)`, then split per group) instead of 500 queries. Same verdict; saves
   most of the ~4 s per cycle in the first half of each month. Risk low-medium (the sync and
   async twins must stay in step, docstring rule).
3. **Read coc.py `type` once in `build_war_payload`** (`is_cwl` = `type == "cwl"`): removes ~1/3
   of the strptime calls. The `str(Timestamp)` values stay as they are (stored format, Pitfall 55).
   Small, very low risk.
4. **Leaderboards (6.7-11 s CPU per cycle)**: the second-largest phase, not covered by the
   Phase-1 profile. Needs its own measurement before any proposal.
5. Open: the role-sync `members_dict` cost.

## 7. Build 229 (approved 2026-12-13: proposals 1, 3, 4; 2 re-measured first)

- Proposal 1 as described in §6, with coc.py's private `_best_opponent_attacker` read directly
  (falls back to the coc.py property if the attribute is missing), pinned by a reference test
  against coc.py's property on random wars with ties and double attacks on one base.
- Proposal 3 as described.
- Proposal 4: `PROFILE_LEADERBOARDS=<n>` profiles the leaderboards phase of the next n cycles,
  same mechanism and output as `PROFILE_PHASE1` (`leaderboards_profile_<stamp>.{prof,txt}`,
  `[LEADERBOARD-PROFILE]` lines). The "event-loop thread only" note of both is corrected.
- Proposal 2 NOT built: on the DEV copy one sweep cycle costs ~170 ms of page queries (the
  keyset page query walks all 657k `cwl_league_groups` rows, 95% already ended, to find the
  5,809 unended groups) plus ~525 ms of per-group completion queries; batching those saves only
  105 -> 87 ms per 500 groups (~12% of the sweep). Options for the owner instead: (a) a partial
  index `WHERE cwl_ended = 0` for the page query; (b) event-driven completion checks (check a
  group when one of its clans gets a CWL `war_ended` row) so the rotating sweep runs only the
  cheap time test; (c) fewer batches per cycle (delays early marking).

## 8. PROD results Build 228 (40 h) and Build 229 (2026-12-15)

Phase-1 CPU per clan (cpu / clans; note `[PHASE-1-CPU]`'s own `ms/clan` is wall-based), cycles
with 900-1150 clans: Build 228 21.9 ms (14 Dec), 19.6 ms (15 Dec); Build 229 17.1 ms (15 Dec,
7 cycles): about -13% at matched load, consistent with the payload change. The CWL-ended sweep
fell to 0.3-0.7 s after the window closed on 2026-12-15, as expected.

**New, largest cost: `war-notifications` grows with uptime.** Build 228: 0.2 s after the
restart, 8.6 s after 20 h, 14-17 s CPU per cycle after 26-40 h; Build 229 after its restart:
0.5 s. `[NOTIFY-TIMING]`: `active_wars` 242 -> 27,600; `get_active_wars` 5-14 s (a worker
thread, but GIL-bound CPU) plus `war_loop` ~9.6 s (`_process_war_for_notifications()` for
every war). `active_wars` follows `CACHE.in_war_clan_tags` / `temp_war_objects` (289 -> 32,468
over the same hours): every in-war clan Phase 1 has fetched since the restart, most of them with
no subscribed guild and no player that has reminders on. The same retained payloads are the
heap growth behind the 7-9 s gen-2 GC pauses (#0163: census 2026-12-15 4.5M objects, dicts
+2.47M, lists +1.29M vs the night before).
Candidate fix: pre-filter to wars that can produce a notification (clan has a channel
subscription, or a member/opponent is in `_notification_player_index` /
`_notification_watcher_index`) before building and looping; verify first what
`_process_war_for_notifications()` needs per war and why the restart count (776) differs so
much from the 40 h count (does a restart lose real reminders, or does uptime keep stale ones?).

`reposts` phase: 7-9 s wall / 0.1 s CPU per cycle since 2026-12-14 04:xx (waiting, not CPU);
0.9 s on Build 229. Not yet analysed.

Leaderboards profiles (Build 229, two warm runs, 23.8 s self time, all threads):
- Text-width measurement ~28%: `text_display_width_float` / `discord_wcwidth` /
  `unicodedata` per character, 56k calls from `best_practice_player_cell()` -> `width_int()`.
  Candidate: memoise the width per string (names repeat every cycle).
- `QBwarsim._run_sim_prebuilt` 17% (10,000 simulation runs per cycle). Candidate: reuse the
  result while the war's attack state is unchanged.
- `generate_cwl_group_image()` (matplotlib, 3 renders per cycle) most of the rest. Candidate:
  skip the render when the group's data is unchanged.
- `glob` `_iterdir` 116k directory entries per 2 cycles: a directory listing per cycle.

## 9. Build 230 (approved 2026-12-15): notification pre-filter, payload cache for tracked clans

Cause (§8): during uptime every Phase-1-fetched clan's in-war state enters
`CACHE.in_war_clan_tags`/`temp_war_stats`, and every non-ended payload enters
`temp_war_objects` (cap 100,000). The startup loader already restricts both to clans with
`has_active_subscriptions` ("notifications and leaderboards only apply to subscribed clans");
the runtime path never did, so a restart hides the growth for a day.

1. `war_notifications._get_active_wars()` skips a war that cannot produce a notification before
   building its `war_data`: the clan is not tracked (`has_active_subscriptions`, a superset of the
   channel-post rule "direct or family subscription") AND no war member is in
   `_notification_player_index` or `_notification_watcher_index`. Those wars reach neither a DM
   (no Discord id for any member, no watcher) nor a channel post (no subscribed guild), and
   `_process_war_for_notifications()` has no other effect, so the sent notifications are
   unchanged. Expected: 27k -> ~1k wars per cycle after a day, ~14-16 s CPU per cycle saved.
2. `save_war_object()` keeps the payload in `temp_war_objects` only for tracked clans (the same
   rule as the startup loader); other clans' entries are dropped. `get_current_war_data()` reads
   the temp file on a miss (unchanged fallback). Readers: war info text (tracked clans) and CWL
   group stats (group-mates of tracked clans: a few extra file reads per render during CWL).
   Expected: `temp_war_objects` stays at ~1k instead of 32k after a day, ~2.5M fewer live dicts
   and lists at the nightly census, shorter gen-2 GC pauses (#0163 Finding A).
   `temp_war_stats` is NOT restricted: player search and the Phase-3 merge read it for all clans.

Verify on PROD: `[NOTIFY-TIMING]` active_wars stays near the restart level after 24 h;
`[MEM-GAUGES]` temp_war_objects stays ~1k; `[CYCLE-PHASES]` war-notifications < 1 s after 24 h;
`[HEAP-CENSUS]` live objects and `[GC-AUTO]` pause lengths lower than on 2026-12-15; DM and
channel reminders still arrive (sent counts in the log comparable).

## 10. Build 231 (approved 2026-12-15): CWL-ended sweep, one batch per cycle

Option (c) of §7: `CWL_ENDED_SWEEP_BATCHES_PER_CYCLE` 5 -> 1. Cuts both parts of the sweep
(page query and per-group completion queries) by ~80%, ~4 s -> ~0.8 s per cycle during the
first half of a CWL month. Cost, accepted by the owner: a finished group is flagged up to ~1 h
after the sweep could have (full rotation ~12 cycles instead of ~2.4), so its clans can do
redundant league-war lookups for that hour; on day 15 the window-closed marking of all groups
takes ~1 h instead of ~12 min. Standings are never touched; `/cwlinfo` renders set the flag on
their own. (a) and (b) not built. Verify in January: `cwl-ended-sweep` in `[CYCLE-PHASES]`.

## 11. Build 232 (approved 2026-12-15): leaderboard memos

From the Build 229 leaderboard profiles (§8): text width ~28%, `_run_sim_prebuilt` ~17%
(10 wars x 1,000 simulations, in-process, the pool never starts at n_sim=1000), and
`generate_cwl_group_image` most of the rest during CWL. All three now memoized
(PERFORMANCE_TUNING.md, "Leaderboard pass: render only what changed"):

- Width: per-character and per-cell cache. Offline, 800 real names: 129 ms -> 23 ms cold,
  0.1 ms warm. Old and new output identical for 63,004 DEV names x 3 widths plus 3,000 random
  Unicode strings.
- Win probability: memo keyed on the simulation inputs; the owner accepted that the posted
  win % stays fixed while a war does not change.
- CWL image: re-rendered only when standings change; no effect until CWL starts on 1 January.

Verify on PROD: the leaderboards phase in `[CYCLE-PHASES]` after a day of uptime; in January the
CWL image render count.

## 12. PROD 2026-12-15..18 (Build 232): leaderboards phase 1 s -> 430 s; Build 233

From 2026-12-16 22:14 every cycle takes ~460-575 s (before: 20-75 s). All of it is the
leaderboards phase (~430 s wall / ~315 s CPU): the four boards (attack, defense, missedattacks,
avgstarsbyth) of family `#28D925AF14` (12 clans) run ~6.8 min in parallel, ~75 s CPU each, and
their content is unchanged almost every cycle. Same in every slow cycle. Coincides with two
never-seen players joining member clan `#2RLU2QCL2` at 22:14:00; nothing else changed.

Not reproducible on DEV (DB copy of 2026-12-15): the same boards take 0.2 s, also with both
players in the roster; the cross-clan query `get_player_attack_history_sync()` takes 0.05 s with
the same index plan either way; ANALYZE ran 18 h before and left the war-table statistics as
they were. Next: one `PROFILE_LEADERBOARDS=1` cycle on PROD (owner, pending).

Side effect: clan autocomplete walked all ~555k `clan_name_cache` entries on the event loop per
keystroke; sharing the GIL with the leaderboard threads it stalled the loop up to 11 s. Build 233
builds the tracked set from its sources (`collect_tracked_clan_tags()`) and runs a typed search
over all known clans in a worker thread. A skip of unchanged boards is deferred until the
profile shows whether the time is in loading (which such a skip cannot avoid) or after it.

## 13. Cause found (2026-12-18, fresh PROD copy): zero-attack query plan flip; Build 234

The PROD `PROFILE_LEADERBOARDS` cycle (18:24, Build 232) showed only ~30 s of Python work in a
434 s phase; the time sat under `_load_history_rows()` with `get_player_attack_history_sync()`
at 0.00 s cumulative, i.e. inside SQLite. On the 2026-12-18 copy the family board took 274 s,
all in one `execute`: the method's second query (`attack_order = 0`, players who missed every
attack). Its plan flips at 128 player tags from `idx_wa_player_tag_date` to the partial index
`idx_wa_zero_attacks`, whose statistics (`7621864 1001` main, `16526612 1001` history, an
artefact of `analysis_limit=1000`) claim ~1,000 rows per value. Measured: 127 tags 0.00 s,
128 tags 276 s. The family roster is 143 now (98 in the 2026-12-15 copy); the two players who
joined at 22:14:00 on 2026-12-16 took it across 128.

Fix (Build 234): `+attack_order = 0` in the three lookups (player cross-clan, clan, player war
history); the index stays for the COUNT in `get_global_db_statistics_sync()`. Regression test
loads PROD's `sqlite_stat1` rows and checks the plans at 1/127/128/143/400 tags (fails at 128
without the fix). Pitfall 84 records the rule. Verify on PROD: leaderboards phase back to ~1-5 s,
cycles back to ~40 s.

Result on PROD (Build 234, 2026-12-18 19:38): cycles 68 s cold, then 21 s; leaderboards 4-13 s.

## 14. Build 235 (approved 2026-12-19): update cycles keep running during the history migration

PROD night of 2026-12-19: nightly maintenance 44m53s, of which the hot->history migration took
40 min (day 2026-10-04: 2.26M rows at 938 rows/s) and the weekly `history.war_attacks` recount
3 min. The whole routine held `db_maintenance_idle_event`, so no update cycle ran from 04:03 to
04:48; the first cycle after it took 158 s (5,645 clans due for their 22 h check, median 651).
The doubled days are the CWL weeks (3rd-8th of each month, ~2.1M rows/day against ~1M; counted
in the DEV copy), so this recurs each month for ~6 nights, ~75 days after the CWL week.

The gate covered the whole routine because the routine used to be only the archive move plus
the EXCLUSIVE-lock DB step. The migration holds no exclusive lock and doesn't block commands.

Changes (this relocates the migration's cost next to the cycles; it doesn't shrink it):
- `run_nightly_maintenance_routine()` owns the gates. `db_maintenance_idle_event` (cycle gate)
  is held for the archive move (cycle prescan lists the archive) and for Steps 1-3, which first
  wait for a running cycle to end (`cycle_idle_event`). Migration, purges, statistics refresh
  and GC sweep run alongside cycles. The callers no longer clear/set it themselves.
- New `QBcore.nightly_routine_idle_event`, held for the whole routine. `do_maintenance_shutdown()`
  waits for it, so Maintenance Start, a deferred shutdown at cycle end and the RSS restart never
  close the DB mid-migration. /admin Execute Nightly Maintenance refuses while it is held.
- Migration batches 20,000 -> 2,000 rows: at ~940 rows/s a 20,000-row transaction holds the write
  lock ~21 s, past the sync pool's 5 s `busy_timeout`, so the cycle's war writes would fail with
  "database is locked". ~2 s per transaction stays under it.
- The per-batch boundary probe (`ORDER BY id LIMIT 1 OFFSET n`) sorts the whole remaining day
  each batch (0.1 s on DEV for a 2M-row day, ~1 s on the NAS); at 2,000-row batches that would
  add ~18 min a night. Boundaries are now computed once per day and table (one sorted pass,
  every n-th id), then each batch deletes up to the next boundary.
- The routine no longer overwrites `current_cycle_phase`; the stall sampler appends
  `+nightly-maintenance` while the routine runs.

Verify on PROD: `[CYCLE-START]` lines between `[NIGHTLY-MAINTENANCE] START` and `END`; no
"database is locked"; the cycle gate logged only around `[DB-MAINT]`; migration rate.

## 15. PROD outage 2026-12-20 (Build 235) and Build 236 (approved 2026-12-20): §14 reverted

Night of 2026-12-20 on Build 235 (`src 92d94c2b` = `a54042d`):
- 04:00:15 migration of day 2026-10-05 starts; a cycle runs alongside (04:04:29, 157 s instead
  of ~35 s: phase1-fetch 117.9 s wall / 50.6 s CPU, waiting on the DB).
- 04:06:46 `[HIST-MIGRATE] ERROR: database is locked` on the DELETE. The batch began with a plain
  `BEGIN`; its `INSERT ... SELECT` opened a read snapshot of main, the cycle's sync war flush
  committed to main, and the DELETE then needed a write lock on a stale snapshot:
  SQLITE_BUSY_SNAPSHOT, returned at once without a busy wait. The batch rolled back; earlier
  batches were complete, the day marker didn't advance.
- 04:07:06 the cycle ended. `cycle_idle_event` is set before the cycle's tail, so
  `_hold_update_cycles()` returned and `nightly_db_maintenance()` closed the async connection
  while the tail ran `is_history_migration_due()`: `ProgrammingError: Cannot operate on a closed
  database`. `periodic_main()` only caught `RuntimeError` around `main()` and nothing in its
  tail, so the task ended ("Task exception was never retrieved"). Discord stayed connected; no
  cycle ran until the owner's Maintenance Start at 06:59.

Build 236:
1. The routine holds the cycle gate for its whole run again (as up to Build 234). Its first
   step, the archive move, touches no DB, so the tail of the cycle that spawned it is done
   before the first DB step. Running the migration alongside cycles needs its own design
   (a gate that means "the cycle loop is asleep", not "main() returned"), if ever.
2. `periodic_main()`: `except Exception` around the cycle (log with traceback, back-off, next
   cycle), and the tail after a successful cycle wrapped in one try with the same handling.
3. Migration batches `BEGIN IMMEDIATE`: the write lock is taken before the first read, so a
   competing writer means a busy wait, not SQLITE_BUSY_SNAPSHOT.
4. Batches back to 20,000 rows (nothing writes alongside); the once-per-day boundaries stay.
   Kept from §14: `nightly_routine_idle_event` (shutdown paths wait for it, /admin refuses a
   second run), the stall sampler's `+nightly-maintenance` label.

Verify on PROD: `[CYCLE] Waiting for nightly DB maintenance` right after `[NIGHTLY-MAINTENANCE]
START`, no `[CYCLE-START]` until `END`, the migration completes, cycles resume. Data check on
the backup of 2026-12-20: `war_attacks` rows dated 2026-10-05 in main + history = 2,071,926 (the
count in the 2026-12-18 DEV copy).
