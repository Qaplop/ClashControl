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
