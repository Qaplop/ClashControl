# Code comment history

Long, dated comment blocks that were condensed to their current "why" (Build 224, 225)
(2026-12-13). The code keeps the rule; this file keeps the measurements, incident
narratives and superseded reasoning they were derived from. Frozen record: line numbers are
from before the condensation, and the anchor is the first code line after each block.

## ClashControl.py:194

Anchor: `_CHUNK_COLLECT_EVERY: int = max(0, int(os.getenv("GC_CHUNK_EVERY", "500") or 500))`

```python
# Split the per-cycle collection into slices small enough to be invisible. (2026-09-04)
#
# WHY: even after release_war_object() removed 78% of the garbage, the single end-of-cycle
# gc.collect(1) still cost 1.135s on PROD — because a sweep's cost tracks what it WALKS, and
# most of that is the live young generation, not the garbage found. Collecting more often, in
# smaller slices, shrinks the young generation each pass. Measured at cycle shape: max pause
# 5.8x lower at every-500, with total GC time slightly LOWER than one big collect (dead objects
# stop being re-walked by later passes). 1.135s / ~5 lands ~0.2s — under the [LOOP-LAG] warn
# threshold and 15x under Discord's 3s ACK deadline, i.e. genuinely invisible.
#
# This is what makes the remaining coc.Clan garbage a non-problem WITHOUT lifetime tracking:
# cached clans are handed to callers and live up to 600s, so severing their back-references the
# way release_war_object() does for wars would risk breaking a caller still holding one. Making
# the collection invisible needs no ownership analysis at all.
#
# Why mid-cycle collection is safe here when automatic collection was not: the problem with the
# automatic collector was the *generation depth* (gen-2 sweeps walking the whole heap), not the
# timing. gen-0 is shallow, and the in-flight population is semaphore-bounded (~50 clans), so
# each pass walks almost nothing live. Measured: no gen-2 backlog growth across cycles, so
# promoted survivors do not accumulate.
#
# every-100 measured WORSE than every-500 (per-call overhead dominates) — do not lower this
# without re-measuring. GC_CHUNK_EVERY=0 disables chunking.
```

## ClashControl.py:243

Anchor: `gc.callbacks.append(_log_slow_gc)`

```python
    # Name-based (not identity-based) dedup guard: QBdiscordcmds.py does
    # `from ClashControl import GLOBAL_GUILD_ID, run_nightly_maintenance_routine,
    # is_history_migration_due` at module level. Since this file runs as
    # `__main__`, that import makes Python load it a SECOND time under the
    # module name "ClashControl" (sys.modules has no entry for "ClashControl", only
    # "__main__", so it doesn't recognize this as already-loaded) — re-running
    # every top-level statement in this file a second time. The
    # `if __name__ == "__main__":` guard at the bottom correctly stops that
    # second execution from starting a second bot connection, but a bare
    # `gc.callbacks.append(...)` isn't idempotent: each execution creates a new
    # closure object, so the list ends up with two separate entries and every
    # real GC pause gets logged twice (confirmed live in prod 2026-08-08 —
    # every [GC-AUTO] line appeared as an exact near-duplicate pair). Checking
    # by `__name__` instead of object identity catches the duplicate across
    # separate executions, where identity checks (`is`/`in` on the function
    # object) can't. The root cause (the circular import itself) is left
    # alone — fixing that is a larger, separate change — but ANY future
    # module-level code here that mutates shared/global state (not just
    # simple def/class/import) needs the same kind of guard, or it will
    # silently double up too.
```

## ClashControl.py:1210

Anchor: `_passive_refresh_candidates: list[tuple[str, str]] = []  # (clan_tag, sort_key)`

```python
    # Categorize clans based on subscription status and last update time.
    #
    # PERFORMANCE/BLOCKING NOTE: CACHE.clan_name_cache holds ~380K entries in
    # PROD (every clan ever encountered via CWL family harvesting, not just
    # this cycle's active/inactive counts). This loop is 100% synchronous
    # (dict lookups + cached datetime parsing, no I/O) and previously had NO
    # yield points, so it ran as one uninterrupted ~4s block every single
    # cycle — freezing Discord heartbeat/gateway processing and slash-command
    # handling for that whole duration, every ~5 minutes, day-round. Confirmed
    # via clashcontrol/scripts/log_time_gaps.py: a consistent ~4.1-4.2s silent gap
    # between "Starting clan war info updates..." and the next log line, every
    # cycle, regardless of how many clans were actually due for update.
    # Fix: yield every 2000 clans so the event loop can interleave heartbeat/
    # interaction handling; ~380K/2000 = ~190 yields/cycle at negligible
    # overhead (asyncio.sleep(0) is a few µs), bounding any single blocking
    # stretch to a small fraction of the original ~4s.
    #
    # SUPERSEDED (2026-09-04) — the population shifted, read this before trusting the
    # paragraph below. The ">99.9% are passively-tracked" premise held in 2026-07 but does
    # NOT any more: CWL discovery has since promoted a large share, and track_war_updates=1
    # is now 152,402 of 461,933 (33%). Measured consequence: the fast-rejected majority is
    # CHEAP (~3.7 us/clan) and the tracked minority is EXPENSIVE (~43.9 us/clan), so the
    # cost is NOT "pure per-iteration loop overhead" — it is concentrated per-clan
    # computation in the tracked path. Skipping the rejected 312K entries entirely (the
    # tracked-clan index) bought only ~1.2s of a 7.8s loop, exactly because they were the
    # cheap ones. The real wins were memoizing the per-clan constants that path recomputed
    # every cycle: see _backdated_for() (~63%) and _recheck_cutoff_for() (~31%).
    #
    # MICRO-OPTIMIZATION (2026-07-18): measured >99.9% of the ~380K entries
    # are passively-tracked enemy clans (track_war_updates=False) that get
    # rejected on the very first check — the cost is pure CPython per-
    # iteration loop overhead, not wasted per-clan computation. Two cheap
    # wins that don't change any polling-eligibility semantics:
    #   1. Snapshot `.items()` instead of `.keys()` + a second `[clan_tag]`
    #      dict lookup per clan — halves the dict-lookup count. Still a full
    #      `list(...)` snapshot (not a live view) because this loop yields
    #      via asyncio.sleep(0), and other coroutines (e.g. WAR-DISCOVERY
    #      upserting a newly scouted enemy clan) can mutate
    #      CACHE.clan_name_cache between yields — iterating a live view
    #      would risk "dictionary changed size during iteration".
    #   2. Replace the per-clan isinstance() check with EAFP (try/except
    #      AttributeError) around the two most common fast-reject lookups.
    #      isinstance() has real per-call overhead at this iteration count;
    #      exception handling costs ~nothing when no exception is raised,
    #      which is true for >99.9% of entries.
    # NOT changed: this remains an O(n_all_clans) scan. A real fix (an
    # incrementally-maintained "pollable clan tags" set/index) was
    # considered but rejected for now — it requires touching every one of
    # the ~6-8 call sites that create/mutate track_war_updates/is_deleted,
    # and this exact class of stale-derived-state bug has bitten this
    # codebase before (see changelog: ~40K Master III+ clans silently
    # stopped being polled). Not worth the correctness risk for a step
    # that's already non-blocking.
    # Passive-clan monthly refresh (Phase 1.6, see CLAN_WAR_TRACKING.md write-path 8)
    # piggybacks its candidate discovery on THIS loop instead of running a second
    # full clan_name_cache scan: this loop already visits every clan every cycle
    # and fast-rejects exactly the track_war_updates=False population Phase 1.6
    # needs — collecting candidates here during that already-paid-for pass cut a
    # ~5s redundant second scan entirely (confirmed via prod [CATEGORIZE-TIMING]
    # vs the old separate [PASSIVE-REFRESH] scan line, both ~5s for the same
    # ~420K clans).
```

## ClashControl.py:1480

Anchor: `_MAX_INACTIVE_PER_CYCLE = 5000`

```python
    # ---- Thundering-herd guard ----
    # After a restart or mass-expiry, thousands of inactive clans can expire
    # their 22h check simultaneously.  Cap per-cycle to keep cycles short.
    # Stalest clans (longest since last update) get priority.
    #
    # War-critical clans (temp_war_metadata.state preparation/in_war) are EXEMPT
    # from the cap: their poll must capture the in_war snapshot before the battle
    # day ends, otherwise the preparation temp file is never overwritten and later
    # gets removed as stale.  Smart-backdating schedules these polls at a precise
    # time, but a staleness-only cap would defer them behind the huge warless
    # backlog (starvation), defeating the schedule.  Active-war clans are extremely
    # rare in the inactive pool (~2 per 5000), so exempting them is near-zero cost.
    #
    # 2026-09-05 (Stage 3 follow-up): raised 1500 -> 3000 -> 5000 over the course of the day, each
    # step applied on PROD first and observed there before being brought back into the source.
    # 5000 was observed to fit both the cycle-time and the memory budget on PROD. Note this
    # returns the cap to its original pre-tracker-#0009 value: the 5000 -> 1500 cut below was
    # made for a memory cost that Stage 3 has since removed, so this is a revert of that
    # mitigation rather than a new tuning.
    #
    # ⚠️ EVERY MEMORY FIGURE BELOW IS DEPRECATED FOR THE CURRENT CODE. They were measured before
    # Stage 3 and describe a cost model that no longer holds: fetch_results held a coc.ClanWar per
    # polled clan then, and holds only the (much smaller) payload dict now. Treat them as
    # historical context for why a cap exists at all, NOT as a current bound, and do not derive a
    # new number from them.
    #
    # MEASURED 2026-09-06 (tracker #0009, PROD build 26/27, 13.5h uninterrupted, 159 cycles): this
    # cap does NOT have a significant influence on RSS. Pairing each cycle's RSS against its clan
    # count gives r=-0.83 (ANTI-correlated) — the single highest-N cycle (4376 clans, near this
    # cap) had the LOWEST RSS of the whole run (1721 MB), while RSS climbed to 7481 MB overnight as
    # clan-count-per-cycle fell. There is no per-clan slope to derive here, and no ceiling to find
    # by raising this cap further — 5000 stays as-is; the actual RSS driver (concurrent-active-war
    # count and/or the still-coc.py-object-based CWL league-war/group caches, NOT this throttle)
    # is tracked separately as bug #0106. Do not re-run this cap-vs-RSS comparison expecting a
    # different relationship to emerge — the data says this isn't where the cost lives.
    #
    # Historical (pre-Stage-3, 2026-08-29, tracker #0009), retained for context only: the cap was
    # lowered 5000 -> 1500 as a memory bound rather than a runtime one, because every clan polled
    # in a cycle was held simultaneously — its coc.ClanWar in fetch_results until Phase 3
    # consumed it (each pinning ~120-170 KB of raw API payload via coc.py's un-exhausted
    # _iter_members generator), plus its coc.Clan in coc_clan_cache (~69-90 KB each). A
    # 3800-4200-clan wave cost +541 to +700 MB of RSS in a SINGLE cycle on PROD while quiet
    # cycles gave back only 10-40 MB, so each wave ratcheted the floor up until the process sat
    # at ~6 GB. Cycle-size distribution over 963 cycles: median 669, p75 857, p90 1317, p95 1929,
    # mean 817.
    #
    # War-critical clans stay exempt from the cap below regardless, so nothing latency-sensitive
    # is deferred by this.
```

## ClashControl.py:1642

Anchor: `_FETCH_CONCURRENCY = 50`

```python
    # ============================================================================
    # PHASE 1: PARALLEL API FETCHES (async, all clans simultaneously)
    # ============================================================================
    # Semaphore to cap concurrent CoC API fetches.
    # Without this, asyncio.gather launches ALL clans simultaneously (potentially
    # thousands of tasks), creating hundreds of concurrent outgoing connections.
    # 50 balances throughput vs API/SSL connection pressure. ==> 20 for more safety margin.
    # 2026-09-04: 20 -> 50, RETRYING a change that failed on 2026-09-03.
    #
    # That first attempt (25.6 -> 23.4 clans/s, i.e. nothing, while latency went 0.78s ->
    # 2.14s) was run against a broken rate limiter and a 6-thread to_thread pool: coc.py's
    # BatchThrottler gated on time.process_time() rather than wall-clock, so the real
    # request ceiling was unrelated to throttle_limit, and every temp-file write queued
    # behind min(32, cpu_count+4)=6 threads.  Both are fixed (WallClockBatchThrottler at
    # 80 req/s; explicit 16-worker executor), so the earlier null result no longer describes
    # this system and is not evidence against retrying.
    #
    # What now says there is headroom: [PHASE-1-CPU] shows cores_busy between 0.43 and 0.89
    # with ms/clan correlating at -0.87 — the SLOW cycles are the IDLE ones, spending up to
    # 57% of Phase 1 waiting rather than computing.  Extrapolating each cycle to
    # cores_busy=1.0 puts the CPU-saturation ceiling near 50 req/s, comfortably under the
    # 80 req/s throttle, and reaching it on the worst cycles needs ~47 concurrent.
    #
    # FALSIFIER: cores_busy on [PHASE-1-CPU] must rise toward 1.0 AND ms/clan must fall.
    # If concurrency rises while cores_busy stays ~0.43 and ms/clan stays ~70, the wait is
    # per-request API latency, which no amount of concurrency reaches — revert to 20 and
    # stop pulling this lever.  Watch api_fail:Network in [CYCLE-SUMMARY] too: the failure
    # mode for too much concurrency here is SSL/connection pressure, not 429s (the
    # throttler bounds the request rate independently).
```

## ClashControl.py:2831

Anchor: `try:`

```python
        # Step 5: nightly full GC sweep — a BACKSTOP since 2026-09-08, no longer the only
        # reclaim path. Automatic collection is enabled again (see the [GC-POLICY] block near
        # the startup gc.freeze()), so CPython reclaims continuously and this exists to catch
        # anything that policy misses, and to give a measured full-sweep datapoint per day.
        # NOTE: this runs AFTER nightly_db_maintenance() has cleared db_maintenance_mode, so
        # Discord commands are NOT blocked during this sweep; its pause is visible to users.
        # It still belongs in this low-traffic window rather than the update cycle's sleep
        # window (the bot is idle then, which is when users are most likely to be interacting).
        #
        # NO LONGER unfreeze()/re-freeze() (2026-09-08, tracker #0106). It used to do
        # unfreeze -> collect -> collect -> freeze, and the re-freeze was the problem:
        # gc.freeze() moves EVERYTHING currently tracked into the permanent generation, so
        # running it at 03:00 froze whatever happened to be live at that instant — the
        # in-flight war population, coc_clan_cache, the CWL caches — not just the permanent
        # baseline. Measured: the startup freeze covers ~616k objects (clan_name_cache +
        # temp_war_metadata + discord.py's caches, all genuinely permanent), while the nightly
        # re-freeze covered 1,282,713-2,903,579 — 2 to 4.7x as many.
        #
        # Those extra 0.7-2.3M objects are transient, and freezing them is not harmless:
        # frozen objects are exempt from cyclic collection. Acyclic garbage still dies by
        # refcounting, but coc.py's graphs are cyclic by construction, so a coc.Clan frozen at
        # 03:00 and TTL-evicted at 03:10 became garbage the collector could not see until the
        # NEXT night's unfreeze, 24h later. Under the old disabled-collector policy that was
        # dwarfed by the ~10M/day promotion leak; with automatic collection restored it would
        # be the largest remaining surface the GC cannot see.
        #
        # Dropping the unfreeze/re-freeze pair keeps the startup freeze PURE — only the
        # genuinely-permanent caches, which produce no garbage — while the full collect below
        # still covers everything not frozen. What this gives up is folding post-startup
        # permanent growth into the frozen set (clan_name_cache gained ~400 entries across a
        # day), which is a trivial cost against a six-figure nightly leak.
        #
        # asyncio.to_thread() here only keeps the Discord heartbeat *task* schedulable while it
        # runs (Pitfall 16) — best-effort, never fails maintenance.
```

## ClashControl.py:3655

Anchor: `QBcore.current_cycle_phase = "sleep"`

```python
                # --- Nightly DB maintenance ---
                # Run once per 24 h at exactly 03:00 UTC (hour == 3, minute == 0).
                # Chosen at 03:00 UTC because CWL wars end before ~01:00 UTC, so the
                # heavy burst of war_attacks inserts will have settled and the bot is
                # at its most idle.  WAL checkpoint + REINDEX + ANALYZE typically complete
                # in 30-60s.  VACUUM duration depends on freelist size and disk speed: on
                # an SSD a 1 GB freelist takes ~30s; on a server-machine HDD the same can take 30-60+
                # minutes.  The task runs as asyncio.create_task() so the event loop (and
                # Discord heartbeat) are never blocked — only DB commands are blocked via
                # db_maintenance_mode=True while the VACUUM holds an EXCLUSIVE lock.
                #
                # IMPORTANT (2026-07-18): deliberately placed HERE — after
                # _post_cycle_cleanup() and memtrace have already finished, and after
                # the maintenance_pending/optimize_db_pending/force_cycle_pending checks
                # above (which `continue` early and skip this section entirely) — so
                # the archive-move/DB-maintenance task never overlaps with the same
                # cycle's own cache cleanup or with a concurrent /admin-triggered
                # maintenance/shutdown/immediate-next-cycle request. Previously this
                # was scheduled immediately after "[CYCLE-END] Update cycle completed",
                # racing [ARCHIVE-MOVE] against [COC-CACHE-CLEANUP]/gc.collect() on
                # separate threads for the server-machine's I/O and CPU. Now it only starts once
                # the cycle has truly finished and is about to enter its sleep wait.
                #
                # Persistence: last_db_maintenance is loaded from bot_metadata on the
                # first cycle so a bot restart within the same 03:00 window does not
                # double-fire maintenance.
```

## ClashControl.py:4334

Anchor: `_gc_thresholds = gc.get_threshold()`

```python
            # GC thresholds are set further down, in the [GC-POLICY] block. (2026-09-09)
            #
            # History, because two separate wrong mental models have been coded here already:
            #
            # 1. This used to call gc.set_threshold(700, 10, 20) — "raise the gen-2 multiplier
            #    to 20, gen-0/gen-1 left at their defaults" (2026-08-17,
            #    CWL_PROD_PERFORMANCE_FIX_PLAN.md P2 Step 10). Written against Python <=3.11,
            #    whose default really was (700, 10, 10). **Python 3.12 raised the gen-0 default
            #    to 2000**, so on 3.14 that call silently *lowered* gen-0 from 2000 to 700,
            #    tripling how often gen-0 runs (measured: 1,214 gen-0 collections vs 425 for the
            #    same workload) while buying nothing.
            #
            # 2. The 2026-09-04 replacement comment then claimed threshold2 no longer gates full
            #    sweeps at all, because "3.13 replaced the three-generation collector with an
            #    incremental one". **That is not true of the deployed interpreter.** The
            #    incremental collector landed in 3.14.0 and was ROLLED BACK in 3.14.5; PROD runs
            #    3.14.7, i.e. the classic generational collector, where thresholds gate exactly
            #    what the docs say they gate. The measurement behind that claim (threshold2 of 20
            #    vs 1000 producing the same gen-2 count) is better explained by the
            #    long_lived_pending heuristic, which gates full sweeps independently of
            #    threshold2.
            #
            # The rule both mistakes violate: re-measure on the *deployed* Python version, and
            # check whether a CPython change was later reverted before reasoning from it.
```

## ClashControl.py:4389

Anchor: `if CONFIG.gc_automatic:`

```python
            # Take automatic collection off CPython's schedule and put it on ours. (2026-09-04)
            #
            # WHY: every Discord-responsiveness stall this bot has ever had is an automatic
            # gen-2 sweep. Measured on PROD build 11 — 11 of 11 `[LOOP-LAG]` stalls matched a
            # `[GC-AUTO]` pause within the watchdog's 100ms probe resolution (0.54/0.69/0.74/
            # 0.96/1.05/1.25/1.74/1.27/1.57/1.91/2.42s), while p95 *between* collections was
            # 0.046s. Several exceeded Discord's 3s interaction ACK deadline. GC holds the GIL,
            # so no amount of to_thread-ing or awaiting can hide it (Pitfall 16).
            #
            # The sweeps were also almost pure waste: most reclaimed only 1,350-3,918 objects for
            # that 0.5-1.8s, because an automatic sweep fires on allocation volume and so lands
            # mid-cycle, walking the whole in-flight war population while it is still LIVE.
            #
            # WHY THE GARBAGE EXISTS AT ALL: coc.py's war graph is cyclic by construction —
            # `WarAttack.war` and `WarClan._war` point back at the ClanWar. So ~2,050 wars x ~150
            # objects of *unavoidably* GC-only garbage per cycle; refcounting can never free it
            # (matches PROD's observed collected=320,701 / 273,627 almost exactly). It must be
            # swept. The lever is WHICH sweep, not whether.
            #
            # THE POLICY. Automatic collection off, and instead:
            #   - per cycle, in _post_cycle_cleanup(): gc.collect(1). With nothing being promoted
            #     on CPython's schedule, that entire war population is still in the young
            #     generations, so a young-only collect reclaims all of it without walking the
            #     long-lived heap. Measured at PROD shape: 0.018s and 311,448 objects reclaimed,
            #     versus 0.5-2.4s for the automatic gen-2 sweeps it replaces.
            #   - nightly, in the maintenance window: unfreeze -> full gc.collect() -> re-freeze
            #     (already implemented below). That is where any multi-second full sweep belongs,
            #     because db_maintenance_mode already blocks Discord commands there.
            #
            # Verified over 14 simulated cycles at PROD shape: RSS flat (116 -> 120 MB, no
            # drift), 311,448 objects reclaimed every single cycle, and the nightly full sweep
            # then found just 1,064 objects in 0.001s — a safety net, not the main event.
            #
            # NOTE the sleep window is NOT a safe place to hide a multi-second pause: the bot is
            # idle then, which is precisely when a user is most likely to be interacting with it.
            # Only the nightly maintenance window is genuinely free, because commands are blocked.
            #
            # Deliberately NOT "gc.freeze() every cycle": freezing is right for the large static
            # caches (the startup freeze above makes a full collect measurably free — 0.056s ->
            # 0.000s over 1M objects) and wrong for the war population, which is rebuilt every
            # cycle. Freezing that would make its garbage permanent — the exact pile-up we are
            # avoiding.
            #
            # REVERSED 2026-09-08 (tracker #0106). Everything above this line is the 2026-09-04
            # rationale and it is preserved because the LOOP-LAG measurements in it are real.
            # What it got wrong is the conclusion, and the error is worth stating plainly:
            #
            #   `gc.collect(1)` does not merely fail to reclaim generation-2 garbage — it
            #   CREATES it. CPython promotes every surviving object to the next generation on
            #   each collection. Called at cycle end, while that cycle's war population is
            #   still live, it promoted ~20k survivors per cycle straight into generation 2,
            #   which automatic collection being off then left undrained until 03:00 UTC.
            #
            # Confirmed by direct experiment on 3.14.7 (PROD's version): after surviving even
            # ONE gc.collect(1), a cyclic object is unreachable to every later gc.collect(1)
            # — they free 0 and return in 0.0ms — and only gc.collect(2) frees it. The
            # arithmetic matches PROD: ~480 cycles/day x ~20k promoted = ~9.6M/day, against the
            # 10.1-11.5M the nightly sweep reclaimed. That sweep's own count jumped
            # 211,262 -> 11,457,899 on the first night after the policy shipped, and RSS climb
            # went from ~1.4 MB/min to ~19 MB/min at the run starting 11 minutes after the
            # deploy.
            #
            # The replacement is the established pattern for latency-sensitive Python: keep
            # automatic collection ON and make it cheap, instead of hand-rolling a schedule.
            # gc.freeze() above already removes the large static caches from every scan; the
            # missing half was never freezing but THRESHOLD — objects are promoted only by
            # surviving a collection, so collecting far less often in gen-0 means most die by
            # refcounting before any collection sees them. See clashcontrol/docs/PERFORMANCE_TUNING.md
            # for the sources and the full measurement trail.
```

## QBhelperfunctions.py:2593

Anchor: `_CWL_PROMO_RULES_FROM_2026_05: Dict[str, Tuple[int, int]] = {`

```python
# ── CWL promotion / demotion rules (versioned by season) ──────────────────────
#
# Structure:
#   _CWL_PROMO_RULES_VERSIONED: list of (first_season, rules_dict) pairs,
#   sorted DESCENDING by first_season (newest first).
#
#   Each entry is effective from `first_season` up to (but not including) the
#   first_season of the NEXT entry in the list.
#
#   To add a new rule set for a future season (e.g. 2027-05), prepend a new
#   tuple with the new season string and its rules dict.  The lookup function
#   below handles the rest automatically — no other code needs to change.
#
# Rules dict: league_name → (n_promoted, n_demoted)
#
# ── Rules valid from 2026-05 onwards ────────────────────────────────────────
# Supercell has never published these numbers. Empirically measured 2026-07-26
# via `clashcontrol/scripts/audit_cwl_league_rank.py evaluate-promo-rules` — for every
# clan in a fully-ranked, complete-data 8-clan group in season 2026-07, compared
# its final rank against its CURRENT live league (fetched fresh right after that
# season's promotions applied). Gold League I through Champion League III: huge
# sample sizes (hundreds to 5000+ clans per league) cleanly confirm (2, 2) with
# ~100% consistency at the rank boundary — left unchanged.
#
# Champion League I corrected 2026-07-26: (2, 2) -> (4, 1). n=66, unambiguous:
# ranks 1-4 100% promoted, ranks 5-7 ~89% unchanged, rank 8 ~89% demoted (only
# the bottom rank demotes, not the bottom two).
#
# NOT corrected — inconclusive, see changelog.txt 2026-07-26 and the
# evaluate-promo-rules script's docstring:
#   - Titan League I/II/III, Legend League: the measured data is too noisy to
#     trust — even top-ranked clans show only a ~35/65 split between promoted
#     and unchanged (every other league shows ~100/0 at its rank boundary), and
#     whole groups scatter across Titan I/II/III with often zero members
#     remaining at the group's own recorded league. Initially read as "this
#     tier doesn't follow a rank-based model at all" (e.g. a broader trophy/
#     medal-pool mechanic, the way Legend League already works globally) — but
#     that conclusion doesn't hold up: cross-checking against
#     `reconstruct`'s own confirmation status showed 97.8% of these groups'
#     *recorded* league_rank was never independently verified (all fell into
#     "disagreement" under the old, too-conservative safe-rank band), so the
#     "before" side of every comparison could itself still be the old,
#     never-corrected value. The likelier explanation: Titan/Legend is a small,
#     rarely-independently-verified population, so historical corruption from
#     before the 2026-07-26 root-cause fix has had the most opportunity to
#     accumulate uncorrected there. Champion League I shows the same 0%
#     confirmation rate yet still gave a clean, unambiguous (4, 1) signal, so
#     low confirmation alone doesn't explain the Titan/Legend messiness —
#     genuinely inconclusive without more data. Left at the old placeholder
#     values; revisit with evaluate-promo-rules once a season or two of
#     league_rank populated entirely under the new only-at-group-creation
#     logic has accumulated (should be unambiguous either way by then).
#   - Champion League II: ~5% of groups (19 of 371 sampled) show 6-7 of 8
#     members jumping to a MUCH higher league, including two-tier jumps
#     (Champion II -> Titan III) a single normal promotion can't produce.
#     This looks like leftover corrupted league_rank data our earlier bulk
#     fix didn't catch (i.e. these 19 groups' recorded "Champion League II" is
#     itself probably wrong), not a real promotion-rule quirk — needs manual
#     spot-checking, not a rule-table change.
#
# Titan League I/II/III and Legend League corrected 2026-09-30 (tracker #0146) from Supercell's
# own announcement of the October rollback, which states what this revamp period used: Titan
# promoted 4 / demoted 1 (same as Champion League I), Legend demoted 1.
```

## QBhelperfunctions.py:2751

Anchor: `_CWL_SAFE_RANK_MAX_PROMOTED = 3`

```python
# ── CWL league_rank self-heal ──────────────────────────────────────────────────
#
# Background: cwl_league_groups.league_rank was, before the 2026-07-26 fixes to
# _process_league_group_response (see changelog.txt), sometimes written wrong and
# then frozen once cwl_ended=1 — a clan's *current* league got recorded for a
# group instead of the league it actually played that season. The write-time bug
# is fixed, but a group's *existing* frozen value is never re-examined once
# cwl_ended=1 (see the short-circuit in update_cwl_group_stats below), so any row
# corrupted before the fix stays wrong forever unless something re-checks it.
#
# This performs that re-check every time an ended group's standings are served
# (cheap — in-memory clan_name_cache only, no API/DB calls), using the same
# league-independent "safe middle rank" reasoning validated in
# clashcontrol/scripts/audit_cwl_league_rank.py's `reconstruct` command: no version of
# the promotion/demotion rules below moves a clan more than 3 ranks up or 2 down,
# so a clan ranked outside that band is guaranteed to have stayed in the same
# league the following season. If that clan's CURRENT live league (in
# clan_name_cache) disagrees with the group's frozen league_rank — and the cache
# entry was refreshed within the window where "current" still means "this
# season's outcome" — the frozen value is corrected.
```

## QBhelperfunctions.py:7679

Anchor: `_store = clan_tag in CACHE.coc_clan_cache.protected_tags`

```python
                # tracker #0094, resolved 2026-09-12 from measured data.
                #
                # This used to store EVERY clan, including the ~55K/day this path streams.
                # The original assumption that they are never re-read was made in the same
                # change that added the counters meant to test it, so it was reverted and the
                # decision deferred until real per-population hit rates existed. They now do,
                # from PROD:
                #     protected: 17/93    hit_rate=18.3%
                #     other:      0/11193 hit_rate= 0.0%
                # "other" — everything this poll loop streams — is zero across 11,193
                # requests. That is the large, clean sample #0094 was waiting for, and it
                # holds because this path's own last_checked_via_api gate (12h, 30min for
                # role clans) is far longer than the cache's 600s TTL: it cannot re-read
                # what it stores.
                #
                # Reads stay enabled either way (store_result only gates the WRITE), so this
                # can never cost an extra API call — a fresh entry is still served if one
                # exists. Protected clans (subscribed / family / CWL-group / their war
                # opponents) keep storing, because they DO re-read: 18.3%.
                #
                # Membership test is the same one the hit-rate counters themselves use, so
                # tag normalisation is already proven by those counters being non-zero.
```

## QBwarsim.py:38

Anchor: `CWL_LEAGUE_STAR_DISTRIBUTION: Dict[str, List[float]] = {`

```python
# ---------------------------------------------------------------------------
# CWL league star distribution data (source: clashspot.net, 2026-11 season, refreshed 2026-11-28)
#
# This dict's key set mirrors the current CoC league ladder — the actual single source of truth
# for that ladder is clashcontrol/constants.py's CWL_LEAGUE_ORDER (used to derive
# clashcontrol/ui_cwl_roster.py's CWL_LEAGUE_RANKS picker list, and duplicated as a TS constant in
# activity/client/src/playerPrefs.ts). If a future CoC league-system change adds/renames a tier,
# update CWL_LEAGUE_ORDER (and this dict) together — tracker #0047 was exactly this kind of drift,
# caught only in the picker list, not here.
#
# Rows ordered Legend → Bronze III.
# Columns: [p_0★+missed, p_1★, p_2★, p_3★]
# "missed" (player skipped attack) is merged into the 0★ bucket because
# both outcomes contribute 0 stars to the total.
# Derived from the 5-column breakdown: 3★%, 2★%, 1★%, 0★%, missed%.
#
# Usage: blend these league-level priors with the TH-diff probabilities to
# produce per-attack star distributions that are calibrated to the actual
# performance level of each CWL tier.
#
# Legend League has had real data since 2026-08 (4 groups, 26 clans; 2026-09: 8 groups, 58 clans)
# — no longer needs the Titan League I proxy that 2026-07's table used while Legend was rolling out.
# All leagues below use 2026-09 clashspot.net data (updated 2026-09-30; previously 2026-08,
# tracker #0048). Refresh this table after each CWL season.
# Source columns: [3★, 2★, 1★, 0★_with_dmg, 0★_missed]; the last two are
# combined into p_0★ to produce [p_0★, p_1★, p_2★, p_3★] stored here.
# ---------------------------------------------------------------------------
```

## clashcontrol/QBdiscocmdshelper_cwl.py:2385

Anchor: `if current_clan_by_tag.get(tag) in protective_clan_tags:`

```python
                      # points AT clan_tag itself AND (clan_tag was never actually shared with
                      # anyone, OR this player is themselves a genuine CURRENT/direct member of
                      # clan_tag). "Assigned to other Guild" exists for exactly one purpose
                      # (2026-08-19, project owner's spec, verbatim: "the assigned to other guild
                      # case serves a different purpose namely that a player that is rightfully
                      # member of the current player pool (e.g. because he is a member of this
                      # guild) but is assigned to another guilds roster, those are the player that
                      # should appear in the assigned to other guild category") — a player who
                      # genuinely belongs in THIS guild's pool (current_clan_by_tag.get(tag) !=
                      # clan_tag, e.g. one of this guild's own family-clan members) but was
                      # deliberately drag-assigned INTO a clan another guild manages. A player
                      # whose own LIVE current clan actually IS clan_tag is the opposite: a real
                      # member of the (now-removed) foreign clan itself, who was only ever in this
                      # guild's pool because that clan was temporarily guest-invited — dragging
                      # them into their OWN clan's column doesn't make them "ours assigned to
                      # theirs," so nothing here is worth preserving once that guest invitation
                      # ends, shared or not (live bug report, project owner: he drag-assigned a
                      # real member of a guest clan — first the never-shared Hohenloher Land/Akaza
                      # case, then the SAME symptom again for a genuinely shared clan/StayCalm's
                      # own member "STY - Basement" — into that clan's own column, then removed
                      # the clan; the player stayed behind either as an unexplained "Assigned to
                      # other Guild" entry or lingering in Remove Guest Players instead of being
                      # purged like every other real member of the removed clan). Unconditionally
                      # true for a placement pointing at any OTHER clan regardless of clan_tag's
                      # own shared status or the player's own current clan (the classic
                      # cross-assignment/"foreign-guest conversion" case — see
                      # test_remove_guest_clan_preserves_a_member_drag_assigned_into_a_family_clan,
                      # tests/unit/test_cwl_clan_ownership.py).
```

## clashcontrol/QBdiscocmdshelper_cwl.py:2533

Anchor: `for shared_player in db.get_cwl_shared_clan_players_sync(shared["id"]):`

```python
    # Orphaned-assignment preservation (2026-08-16, live-testing feedback, project owner's spec):
    # the OTHER direction — one of THIS guild's own players (family member or otherwise) who was
    # drag-assigned INTO the shared clan itself lives only in cwl_shared_clan_players, never in
    # this guild's own cwl_assignments (see handle_post_cwl_enrollment_assign's shared-destination
    # branch, which deliberately clears any local assignment row). Once this clan stops being a
    # participating column here, that player would otherwise vanish from the board entirely — not
    # even falling back to Unassigned — since nothing in the payload builder would ever resolve
    # their assignment again. Mirroring every currently-confirmed shared-roster player into a
    # local cwl_assignments row (still pointing at clan_tag, now a "column that doesn't exist"
    # tag) reuses exactly the same mechanism a plain, never-shared guest clan already gets for
    # free when deactivated — its stale local assignment simply survives untouched — and the
    # frontend's new "Assigned to other Guild" column (enrollmentBoard.ts) is what actually
    # surfaces it instead of leaving it silently invisible. Reuses
    # mark_cwl_signup_as_shared_clan_guest_sync for the signup half too (not just the "cross-
    # assigned into MY other clan" case above) — deliberately uniform treatment regardless of
    # whether this particular player is really this guild's own family member or a stranger:
    # stamping origin_shared_clan_id means purge_orphaned_shared_clan_guests_sync will correctly
    # clean up this guild's own now-stale local copy too, the moment the clan's real owning guild
    # ever reassigns this same player away from clan_tag on ITS OWN board — the shared roster
    # itself is untouched by any of this (still exactly what get_cwl_shared_clan_players_sync
    # returns), only local mirrors are ever written here.
    #
    # Scoped to source == 'admin_override' ONLY (2026-08-16 follow-up, live-testing feedback,
    # project owner's spec, verbatim: "all players from that guest clan that are not already
    # assigned to a member clan player roster should be removed from the player pool
    # completely... only [the one deliberately drag-assigned player] should have stayed"). This
    # ONLY controls which players get a NEW local mirror row written here — it does NOT delete
    # anything for anyone else; see the SUPERSEDED note below for why.
    #
    # SUPERSEDED 2026-08-19 (rule f, CWL_ENROLLMENT_PLAYER_POOL_REDESIGN_PLAN.md, live bug
    # report: "Members vanished from player pool after uncheck for StayCalm" — a genuinely
    # cross-guild-shared clan). This loop used to ALSO delete every non-admin_override shared-
    # roster player's existing local cwl_signups/cwl_assignments row here (a "stale local-mirror
    # cleanup" — see git history for the full 2026-08-16 rationale, itself a fix for a real bug
    # at the time) — correct BEFORE rule f existed, but rule f (2026-08-18) requires a mere
    # uncheck+Save to be purely cosmetic for the player pool here too, exactly like the plain-clan
    # branch above (`shared is None`). That deletion is gone: a non-admin_override player's local
    # mirror (if they already have one, from while this clan was still an active, participating
    # column) is now left completely untouched by this function. Deletion of the local pool only
    # ever happens via the explicit "Remove" button (remove_cwl_guest_clan, below) — which itself
    # still preserves a genuine deliberate placement (see the assignment_source write below).
    #
    # Mirror written as assignment_source="admin_override"/locked=True — matching the SAME live
    # values a real drag-and-drop placement carries, not a softer "orphaned_on_detach"/locked=False
    # marker (2026-08-19 fix, project owner's spec, verbatim, confirmed explicitly: "'assigned
    # players remain in their rosters... becomes a guest player automatically' even when the clan
    # is removed" — NOT just on a mere uncheck). _cleanup_local_pool_for_plain_clan_deactivation_
    # sync (called unconditionally by remove_cwl_guest_clan right after this) only ever preserves
    # a row with exactly these values, so writing anything softer here meant Remove silently threw
    # the "preserved" placement away again the instant after this loop wrote it — this now
    # actually survives both an Uncheck AND a subsequent (or immediate) Remove, matching the spec.
    # Excludes a shared_player who is themselves a genuine CURRENT/direct member of clan_tag
    # (2026-08-19 fix, live bug report, project owner: "STY - Basement" — a real StayCalm member,
    # deliberately drag-assigned into StayCalm's OWN column — still got mirrored here and rendered
    # as "Assigned to other Guild" even on a mere UNCHECK, before Remove's own cleanup ever had a
    # chance to run; project owner's correction of the framing, verbatim: "the assigned to other
    # guild case serves a different purpose, namely a player that is rightfully member of the
    # current player pool... but is assigned to another guild's roster" — a real direct member of
    # clan_tag itself was never "rightfully in THIS guild's pool" to begin with, just a foreign
    # player along for clan_tag's guest invitation; reuses members_by_tag, already computed above
    # for the OTHER direction's own membership check). This is the single write-time source of
    # this mirror — fixing it here (not just in _cleanup_local_pool_for_plain_clan_deactivation_
    # sync's later purge) matters because that cleanup step never even runs on a plain Uncheck
    # (rule f, SUPERSEDED note above) — without this, a mere Uncheck (not a full Remove) would
    # already show clan_tag's own real members as "Assigned to other Guild," which is wrong
    # regardless of which action triggered it.
```

## clashcontrol/QBdiscocmdshelper_cwl.py:3208

Anchor: `signups_to_create: List[Dict[str, Any]] = []`

```python
    # Status precedence (plans/cwl-personal-hub.md Phase 4b) — a real cross-guild response beats
    # a standing preference, opt-out seeds 'declined', opt-in seeds 'auto_confirmed', otherwise
    # unchanged 'pending'. Opted-out participants used to be skipped entirely (no row at all);
    # they now always get seeded, since the row itself is what makes them show as Declined on the
    # board and in the season overview instead of silently vanishing.
    #
    # 2026-08-29, project owner's spec (live bug report: DEV's DM guard makes almost the whole
    # board show "Pending" instead of the newer "Not Invited Yet" status, tracker #0043's own
    # icon): a bare 'pending' default means "sent the enrollment DM, awaiting response" — don't
    # seed that for a LINKED participant this guild's own DM-testing guard
    # (CONFIG.cwl_dm_restrict_to_admin) will prevent from ever actually being sent one. Leave them
    # with NO row at all instead (shows "Not Invited Yet" on the board) so "Notify New Pool
    # Members" naturally re-evaluates and catches them the moment DM guard is later disabled (or
    # this runs on PROD) — mirrors the discipline _send_cwl_enrollment_dm_batch's own "seed only
    # who we're about to DM" step (below) already applies to a guest player invited after
    # enrollment started; this just extends it to Start Enrollment's own initial pass.
    #
    # Deliberately does NOT extend this to an UNLINKED participant (discord_id is None): a current
    # pool member must always "enter the pool" (get a row, so they're visible/assignable on the
    # board and counted) regardless of whether they can be DMed — a guarantee
    # test_untracked_guest_clan_members_still_enter_the_pool
    # (tests/integration/test_cwl_guest_clan_live_scenario.py) locks in for a guest clan's
    # freshly-CoC-API-synced members, who commonly have no Discord link at all yet. The board
    # already shows an unlinked participant as "Not Linked" regardless of their seeded status (see
    # enrollmentBoard.ts's own icon precedence), so gating their seed here would change no visible
    # outcome anyway — only the DM-guard case actually changes what the admin sees.
    #
    # Only ever applies to the bare 'template_confirm'/'pending' default — a real existing_global
    # response or a permanent-preference-derived status (declined/auto_confirmed) is a genuine
    # known fact regardless of whether THIS guild's DM can be sent, so those always seed
    # immediately, unaffected by this check.
```

## clashcontrol/QBdiscocmdshelper_cwl.py:3315

Anchor: `all_member_clan_tags = list(set(resolve_guild_member_clan_tags(guild_id)) | set(participat`

```python
    # Auto-assignment seed — the initial "who probably plays where" suggestion, from each
    # player's own last real CWL attack, anywhere (2026-08-14 redesign — see
    # resolve_prior_cwl_assignments()'s docstring). Runs once, here; every later change happens
    # via manual drag-and-drop on the Manage Enrollment board (assignment_source='admin_override',
    # locked=True there). Scoped to the guild's FULL member-clan roster, not just this season's
    # participating clans — the auto-assign target is still restricted to participating clans
    # (nothing else has a column), but the candidate pool it draws players from is every current
    # member of every guild clan, so a player whose real clan didn't opt into CWL this season (or
    # who transferred since their last CWL war) is still correctly resolved and assignable.
    #
    # Unioned with participating_clan_tags (2026-08-16, live-testing feedback: a guest clan added
    # before Start Enrollment ran got a completely empty column despite several of its own current
    # members having real prior-CWL-attack history for exactly that clan) — resolve_guild_member_
    # clan_tags() only ever returns the guild's own family by definition, which structurally
    # excludes every guest clan (the whole point of a guest clan is that it's NOT part of the
    # family). Without this union, a guest clan's own current members were never even in the
    # candidate pool to begin with, so resolve_prior_cwl_assignments() could never place them no
    # matter how much real history they had — this is the exact same union
    # _build_enrollment_payload() (web_bridge.py) already applies to its own player pool, for the
    # identical underlying reason.
```

## clashcontrol/QBdiscocmdshelper_cwl.py:3354

Anchor: `current_clan_by_tag = {m["player_tag"]: m["clan_tag"] for m in all_members}`

```python
    # A player's CURRENT clan wins over resolve_prior_cwl_assignments' stale "last real CWL
    # attack" history whenever that current clan is itself a valid, participating target AND the
    # history it's overriding points OUTSIDE the guild's own clan family (2026-08-19 fix, live bug
    # report, project owner: "when staycalm gets added during the very start of adding the new
    # season the theqcrew members get auto assigned to staycalm and not to the qcrew as they
    # should"). resolve_prior_cwl_assignments' own documented design ("assign to wherever they
    # last actually played, not wherever they're currently rostered") is still exactly right for a
    # player whose CURRENT clan isn't participating this season (or isn't tracked at all) — there's
    # nowhere better to put them, that's the whole reason history is consulted in the first place.
    # But for a player who is a genuine CURRENT member of a clan that IS participating, that's
    # unambiguously where they actually belong right now; some earlier season's history for a
    # totally different participating clan OUTSIDE the family (a guest clan — this override's
    # actual original bug) must never override that live fact.
    #
    # The family-membership guard (2026-08-20 fix, live bug report, project owner: a multi-clan
    # family's own player who genuinely played CWL for the family's OTHER clan (#2JYQ909PC, "The
    # Marines II") last season, then transferred to this family's #2J00L8YRU ("The Marines")
    # afterward — completely normal end-of-season churn — got redirected away from their accurate,
    # one-season-old history to their new current clan anyway, purely because that new clan also
    # happens to participate this season) is what the original fix's own docstring already called
    # out as the intended scope ("most commonly a guest clan") but the code never actually encoded:
    # it redirected on ANY participating current clan, not specifically a foreign/guest one. History
    # that already points at one of the family's OWN clans is real, current-family CWL history, not
    # stale foreign data — it must be left alone; only history pointing outside the family gets
    # redirected to the player's real current (participating) clan.
    #
    # Only ever REDIRECTS an existing entry — never ADDS one for a tag resolve_prior_cwl_
    # assignments left out entirely. That set already reflects every other exclusion this
    # function's caller (start_cwl_enrollment) applies before this point (permanently opted-out
    # accounts, no real CWL history at all) — reusing it here means this override can't
    # accidentally resurrect an excluded player into a fresh assignment/signup; it can only fix
    # WHICH already-valid entry a player has, never manufacture a new one from nothing (see
    # test_no_cwl_history_leaves_player_unassigned / test_skips_permanently_opted_out_accounts,
    # which lock this scoping in).
```

## clashcontrol/cache_manager.py:1210

Anchor: `if clan_tag and message_data.get('mode') != 'whois_player':`

```python
            # Ensure clan exists in database if clan_tag is set — EXCEPT for whois_player entries.
            #
            # THIS IS A REOCCURRENCE, not a first-time bug — same root mistake, different layer:
            # 2026-07-18 (11) already fixed this exact symptom ("/whois player <name> was
            # inserting a bogus placeholder row into the clans table for the reported player's
            # own tag") by removing an identical unconditional `_ensure_clan_exists(clan_tag)`
            # call from db_manager.py's `_save_leaderboard_message_impl()` — that function still
            # carries a loud "Do NOT re-add this call" comment today, and correctly has no such
            # call. But THIS function (the actual public entry point every caller uses —
            # `_save_leaderboard_message_impl` is only reached via `self.db_manager.
            # save_leaderboard_message()` below, called FROM here) had its own, separate
            # `_ensure_clan_exists()` call that the 2026-07-18 fix never touched, since it lived
            # in a different file/function than what that investigation looked at. It ran on
            # every single /whois player-report lookup for over a month, unnoticed, until
            # 2026-08-17 live-testing reproduced the identical symptom the 2026-07-18 entry
            # describes, verbatim.
            #
            # QBdiscordcmds.py's _player_report_logic deliberately reuses this generic
            # "clan_tag" field to store the PLAYER's own tag for whois_player messages — needed
            # so its own "delete the previous whois_player entry for this player" cleanup filter
            # (`v.get("clan_tag") == tag`) keeps working — per that call site's own comment,
            # "player_tag stored here; field is non-FK constrained". `clan_tag` is still saved
            # as-is below either way (still needed for that cleanup filter) — only the
            # clans-table FK-safety call is skipped for this mode.
            #
            # DO NOT re-add an unconditional `_ensure_clan_exists()` call here OR in
            # `_save_leaderboard_message_impl()` (db_manager.py) — this field is NOT guaranteed
            # to hold a real clan tag, by design, in both places that touch it.
```

## clashcontrol/cache_manager.py:3898

Anchor: `_is_new_group = not await db.cwl_group_exists(_group_id, cwl_season)`

```python
            # league_rank is populated ONLY at the moment this exact group is
            # discovered for the first time — checked BEFORE the upsert below,
            # so it reflects whether a row for this (group_id, season) existed
            # coming into this call. That moment is the only one where every
            # member is *guaranteed* to share one league: a freshly-discovered
            # group is necessarily still within its own active season. Any
            # later re-processing of an already-known group (new rounds
            # revealed, repeat polls, etc.) never touches league_rank again —
            # once a season ends, promotions/demotions apply almost
            # immediately and members can diverge to *different* current
            # leagues, so re-deriving from "any member's current league" at
            # that point is a coin flip, not a fact. This bit ClashControl in
            # production twice (see changelog.txt 2026-07-26): a group's
            # league_rank got overwritten with a promoted/demoted member's
            # *post*-season league instead of the league the group actually
            # played. QBhelperfunctions.update_cwl_group_stats's self-heal is
            # the backstop for a group whose league_rank is still empty after
            # this (e.g. the one API call below failed) or, in the rare case
            # something else still gets it wrong — it only ever corrects using
            # a verified safe-rank cross-check, never a blind "any member" guess.
```

## clashcontrol/coc_cache.py:37

Anchor: `MAX_COC_CLAN_CACHE_ENTRIES = 20000`

```python
# Maximum number of coc.Clan objects held in the cache at any time (tracker #0009).
# Before this cap the cache was TTL-only (hard_ttl_seconds), swept once per update cycle
# by clear_expired().  During a 22h-recheck wave a single cycle polls thousands of clans,
# so the cache grew unbounded until the cycle ended — PROD logged
# "[COC-CACHE-CLEANUP] Removed 5007 expired entries", i.e. ~5000 entries x ~75 KB = ~375 MB
# resident inside one cycle.  Steady-state occupancy is 300-800 entries (measured from two
# live memory profiles), so this cap never evicts during normal operation; it only clips
# the waves.  Eviction is FIFO on insertion order, which for a pure TTL cache means
# "closest to expiry first" — the same policy (and rationale) as _MAX_TEMP_WAR_OBJECTS
# in cache_manager.py.
# 2026-09-04: raised 1500 -> 20000.
#
# WHY THE CAP MUST NOT BIND: smart backdating deliberately schedules a CWL clan to be polled
# on consecutive cycles around its war boundary (a few minutes before the war ends, then
# again just after), which is the access pattern this cache was introduced for in the first
# place.  At 1500 the Phase-1 flood evicted entries within seconds of caching them, so that
# pattern could never be served — and worse, any hit-rate reading taken at that cap would
# have described the eviction policy rather than the access pattern.
#
# SIZING: occupancy is bounded by the TTL, not by the cap — an entry lives 600s, so at most
# (600 / cycle_period) cycles' worth of clans are alive at once.  Measured peak is 3,053
# clans/cycle; at the normal 300s period that is ~6.1K entries, and if cycles shorten to
# ~180s (the sleep floor lets them) it is ~10.2K.  20000 keeps roughly 2x headroom over that
# worst case so the cap never becomes the thing under measurement.  Anything from ~12K up is
# equivalent in practice; below ~10K it can start binding during heavy CWL cycles.
#
# MEMORY: entries are 69-90 KB each (see the module docstring — a "lazy" coc.Clan pins its
# whole raw payload).  Realistic peak occupancy is therefore ~0.44 GB at a 300s period and
# ~0.73 GB at 180s — NOT 20000 x 90 KB, because the TTL sweeps long before the cap is
# reached.  Against 10 GB of RAM on the server-machine that is comfortable.
#
# This is currently a MEASUREMENT setting.  hit_rate= is now reported per population
# (protected vs other) on every [COC-CACHE-CLEANUP] line; once those numbers are in, size
# this to what is demonstrably re-read rather than leaving it at a round number.
```

## clashcontrol/coc_cache.py:449

Anchor: `if clan_data.get("has_active_subscriptions"):  # type: ignore[union-attr]`

```python
        # Update player info in user_accounts — restricted to clans actually relevant to some
        # guild (member_clans/member_families or a channel subscription; see
        # update_all_clan_subscription_statuses()'s tracked_tags computation, which is exactly
        # what has_active_subscriptions reflects here).
        #
        # 2026-08-14 incident: this call used to run unconditionally for EVERY clan_obj this
        # process's shared get_clan() cache ever touches — which includes every CWL opponent
        # and family-harvested clan it happens to see (~380K entries in PROD's
        # clan_name_cache), not just a guild's actual member clans. Two consequences, live on
        # PROD within the first cycle after this scope bug shipped: (1) update_player_info_in_
        # user_accounts() does a full O(len(user_accounts)) scan of every registered player
        # TWICE per call, plus a persist_user() DB write for any clan with never-before-seen
        # members — multiplying that cost across thousands of one-off opponent clans instead of
        # a small member-clan set turned every single clan fetch (not just member clans) into a
        # slow operation, observed as "fetching clan data is super slow" and, because
        # periodic_main()'s Phase 1 only checks the shutdown event BETWEEN full cycles (not
        # mid-cycle), made a SIGTERM/kill look unresponsive since a cycle now took far longer to
        # finish; (2) real clan members of clans the guild never configured (e.g. CWL
        # opponents) got auto-added to the UNASSIGNED pool, polluting user_players with accounts
        # nobody asked to track. Gating on has_active_subscriptions fixes both at once.
```

## clashcontrol/config.py:146

Anchor: `vacuum_freelist_fraction: float = 0.15`

```python
    # Fraction of the hot DB that must be free-list before nightly maintenance runs VACUUM,
    # with vacuum_min_freelist_pages as an absolute floor for small/fresh DBs.
    #
    # Was a flat `freelist_count > 500` pages (8 MB at a 16 KB page size). That was right while
    # the hot->history migration deleted a month of rows once a month: the free list sat near
    # zero the rest of the time, so the trigger only fired when there was genuinely something
    # to reclaim.
    #
    # The 2026-09-01 rolling migration broke that assumption. Deleting ~1.2M rows EVERY night
    # frees ~1.1 GB of pages every night, so an 8 MB trigger fires unconditionally — turning an
    # occasional VACUUM into a nightly one. On PROD that is ~7.5 min of EXCLUSIVE lock and hard
    # Discord block (db_maintenance_mode), plus VACUUM INTO rewriting the whole 24-40 GB file to
    # a new one, on NAS-attached SSD, every single night.
    #
    # And it would be reclaiming nothing: in steady state the migration deletes ~1.2M rows/day
    # and the update cycle inserts ~1.2M rows/day, and SQLite reuses free-list pages for new
    # inserts. The free list is CHURN, not waste — the file does not grow. VACUUM earns its cost
    # only after a genuine one-off shrink (a retention change, or a catch-up run), which a
    # proportional threshold still catches while daily churn never reaches it.
    #
    # 0.15 of a 24 GB file is ~3.6 GB, against ~1.1 GB of nightly churn: roughly 3x headroom.
    # Set to 0 to force the old always-vacuum behaviour (the floor then decides).
```

## clashcontrol/config.py:170

Anchor: `history_retention_days: int = 75`

```python
    # Rolling hot-DB retention, in days (2026-09-01 redesign). The nightly migration walks the
    # cutoff toward `today - history_retention_days`, so roughly one day of aged-out rows moves
    # per night instead of a whole month landing on the 1st (which on 2026-09-01 meant ~38M rows
    # and 114 never-completing chunks).
    #
    # The effective cutoff is min(today - N, first day of the previous calendar month) — see
    # WarHistoryDB._history_cutoff(). The floor matters: the documented contract is "hot always
    # holds the current + the immediately preceding calendar month", whose oldest retained row
    # can be 61 days old (day 31 of a 31-day month following a 31-day month, e.g. 2026-08-31,
    # where 2026-07-01 is 61 days back). A plain rolling window shorter than 61 would migrate
    # that day out and break the contract; the floor stops it, so any value is contract-safe.
    #
    # WHY 75 AND NOT SOMETHING SMALLER — this value is load-bearing, do not "optimise" it for
    # disk without re-running the analysis (clashcontrol/docs/DATABASE_ARCHITECTURE.md, 2026-09-01 (c)):
    #
    #   * CWL runs days 1-10 of each month and produces ~2x the normal daily war volume
    #     (2026-08-03..08 held 2.0-2.3M rows/day against a ~1.2M baseline). Data dated day D
    #     migrates N days later, so N decides WHICH days of the month carry the heavy migration.
    #   * At N=60 every single CWL-data migration day lands inside a CWL window — the two
    #     heaviest jobs the bot has, stacked on the same nights. Measured: 227 of 235 over two
    #     years.
    #   * Going SHORTER makes it far worse, not better. Below 61 the calendar floor starts
    #     binding: at N=50 the cutoff freezes for ~1/3 of all days and then jumps up to 12 days
    #     at once — and those jumps land on the 1st of the month, i.e. a ~24M-row night during
    #     CWL. That is exactly the cliff this whole redesign removed.
    #   * N in 71..78 is the only band that is BOTH smooth (floor never binds, cutoff advances
    #     1 day/night, 0 frozen days) AND has zero CWL-data migration days inside a CWL window.
    #     74/75 sit at its centre with 4 days of margin on each side. CWL data from month M then
    #     migrates around days 15-24 of month M+2, in the quiet stretch between seasons.
    #
    # Cost of the extra 15 days over N=60: hot settles at ~92M rows / ~40 GB instead of ~74M /
    # ~34 GB.
```

## clashcontrol/config.py:220

Anchor: `db_mmap_size_mb: int = 1024              # main: hot index upper levels + recent writes`

```python
    # --- SQLite memory budget (tracker #0106, 2026-09-07) -----------------------------------
    # THE GOVERNING CONSTRAINT: the NAS's swap file lives on the HDD root volume, not on the
    # eSATA SSD that holds the DB. So a swapped-out page costs ~10 ms to fault back in, while a
    # dropped DB page costs ~100 us to re-read from the SSD — a ~100x difference. The strategy
    # below is therefore built around one rule: NEVER let the box need to swap. Everything else
    # (a slower query, a colder cache) is cheap by comparison.
    #
    # That rule sorts the two knobs into "safe" and "dangerous", and the sort is NOT intuitive:
    #
    #   cache_size  -> SQLite malloc()s it. ANONYMOUS memory. Under pressure the kernel's only
    #                  way to reclaim it is to write it to swap == the HDD. This is the
    #                  dangerous one, and it is the one that was set generously (64 MB x 9
    #                  connections) before today.
    #   mmap_size   -> clean, FILE-backed pages. The kernel reclaims them by simply dropping
    #                  them; they are re-read from the SSD on next use and can NEVER go to swap.
    #                  This is the safe one. It also avoids double-caching: a page read through
    #                  the mapping exists once in RAM, whereas a read() copies it into SQLite's
    #                  private cache on top of the OS page cache — two copies of every page.
    #
    # So the budget goes: generous mmap (safe, reclaimable, single-copy), modest cache_size
    # (dangerous, swappable), rather than the other way round.
    #
    # WHY THE PREVIOUS 8 GB VALUE STILL HAD TO GO, despite mmap being the safe knob: with an
    # 8 GB ceiling per schema against 24.5 GB + 35.3 GB of DB, SQLite will map arbitrarily much
    # of the file. A large, actively-referenced mapped working set makes those file pages look
    # hot to the kernel, which — at the NAS OS's default vm.swappiness — biases reclaim toward swapping
    # ANONYMOUS memory (the Python heap) instead. Bounding mmap to roughly the hot working set
    # keeps the benefit without giving reclaim that excuse. If vm.swappiness is ever lowered to
    # ~1-10 on the NAS, these ceilings can safely go up again; the low-swappiness setting is what
    # actually removes the hazard, and it is a NAS-side change, not a code one.
    #
    # SIZING, per schema, because the two have completely different jobs:
    #   main    24.5 GB, 16 KB pages. ALL per-cycle write traffic. war_attacks alone is 57M rows
    #           with 7 indexes, so a 50-war batch does ~45k row inserts x 7 index descents. The
    #           interior (non-leaf) B-tree nodes those descents walk are ~40-50 MB (estimated
    #           from sqlite_stat1) -- served from the MAPPING, which is why cache_size does not
    #           have to cover them. cache_size only needs to hold a batch's dirty pages.
    #   history 35.3 GB, 4 KB pages. Not in the per-cycle write path at all: nightly migration
    #           plus user-command UNION ALL reads. Bigger file, colder access -- it gets the
    #           smaller share of both budgets.
    #
    # Total anonymous cost is what matters for the swap rule: (32 + 8) MB x 9 connections
    # = ~360 MB, versus ~600 MB before. Mapped pages are shared across all 9 connections (they
    # map the same files, so the physical pages are the same), so mmap does NOT multiply by
    # connection count -- only the address space does, which is free.
```

## clashcontrol/config.py:271

Anchor: `gc_automatic: bool = True          # was disabled 2026-09-04; that is what caused the clim`

```python
    # --- GC policy (tracker #0106, 2026-09-08) ---------------------------------------------
    # ROOT CAUSE of the ~1 GB/hour heap climb, found 2026-09-08 and confirmed by direct
    # experiment on 3.14.7 (the version PROD runs): the 2026-09-04 policy of
    # `gc.disable()` + a per-cycle `gc.collect(1)` was not merely failing to reclaim
    # generation-2 garbage — it was MANUFACTURING it.
    #
    # In CPython, surviving objects are PROMOTED to the next generation by every collection.
    # `gc.collect(1)` fires at cycle end, when that cycle's war population is still live, so
    # every survivor is promoted straight into generation 2. With automatic collection off,
    # gen-2 was then drained only by the 03:00 UTC nightly sweep. Measured experiment: after
    # surviving even ONE gc.collect(1), a cyclic object is unreachable to all further
    # gc.collect(1) calls (they free 0 and return in 0.0ms) and only gc.collect(2) frees it.
    #
    # The arithmetic matches PROD exactly: ~480 cycles/day x ~20k survivors promoted per
    # collect = ~9.6M objects/day, against the 10.1-11.5M the nightly sweep actually
    # reclaimed. The nightly reclaim count jumped 211,262 -> 11,457,899 at the first sweep
    # after that policy shipped.
    #
    # THE FIX is the established pattern for latency-sensitive Python (see
    # clashcontrol/docs/PERFORMANCE_TUNING.md for sources): keep automatic collection ENABLED and
    # make it cheap, rather than turning it off and hand-rolling a schedule.
    #   1. gc.freeze() after startup — already done, keeps the big static caches out of every
    #      scan. This is why PROD's live-set walk is only ~0.9-4.2s despite a large heap.
    #   2. Raise threshold0 well above the default — this attacks PROMOTION at the source.
    #      Objects are promoted only by surviving a collection, so collecting far less often
    #      in gen-0 means the vast majority die by refcounting before any collection sees them.
    #   3. Leave the nightly full sweep as a backstop and the RSS-restart as a safety net.
    #
    # CPython's own gen-0 default is 2000 (raised from 700 in 3.12). 50,000 is the value the
    # widely-cited Close.com writeup landed on; it is a starting point to be tuned against
    # PROD's [GC-AUTO]/[LOOP-LAG] lines, not a proven optimum for this workload.
```

## clashcontrol/db_manager.py:113

Anchor: `PLAYER_NAME_FTS_ROWID_SCHEME_VALUE = "player_name_search_rowid_v2"`

```python
# player_name_fts's rowid scheme version marker (bot_metadata key) — bump the value string
# whenever the rowid-derivation scheme below changes, forcing _backfill_player_name_search_if_needed
# to rebuild the table once on the next startup instead of trusting stale rowids.
#
# player_name_fts.player_tag is UNINDEXED — FTS5 gives no index of any kind to a non-MATCH
# column, so a plain equality lookup/delete on it (``WHERE player_tag = ?``) has no viable query
# plan and falls back to a full table scan. That was invisible in tests (tiny tables) but became
# catastrophic in PROD the moment player_name_fts held its real ~6.6M rows: every incremental
# war-write flush hit this once per changed player, turning a routine update cycle into hundreds
# of full-table scans back to back and effectively hanging PHASE-3's batched flush (2026-08-17
# PROD incident — the cycle stalled silently right after "[PHASE-3B] Completed").
#
# Fix: give player_name_fts an explicit rowid — the one column FTS5 genuinely indexes — mirrored
# from player_name_search's own SQLite-assigned rowid (looked up via `SELECT ... rowid FROM
# player_name_search`, never computed). `ON CONFLICT(player_tag) DO UPDATE` is a real UPDATE, not
# a delete+reinsert, so a given player_tag's player_name_search rowid is stable across repeated
# upserts — safe to reuse as player_name_fts's rowid indefinitely.
#
# An earlier version of this fix (v1, "tag_hash_v1") derived the rowid from a per-tag blake2b
# hash instead, specifically to avoid this lookup. That measured 355s of pure Python CPU time for
# the one-time ~6.6M-row backfill (6.6M hashlib calls, each with its own encode()/digest()/
# int.from_bytes() overhead) — asyncio.to_thread() kept it from freezing the event loop, but it
# was still far slower than necessary. The lookup approach replaces those 6.6M hash calls with a
# single bulk `SELECT player_tag, rowid FROM player_name_search` (done entirely in SQLite/C).
# Max tags per IN() list in _ensure_clans_exist(). Kept well under SQLITE_MAX_VARIABLE_NUMBER,
# which is only 999 on older SQLite builds (the server-machine's system SQLite among them).
_ENSURE_CLANS_CHUNK = 400

PLAYER_NAME_FTS_ROWID_SCHEME_KEY = "player_name_fts_rowid_scheme"
```

## clashcontrol/db_manager.py:1904

Anchor: `await self._create_index_if_missing(`

```python
        # idx_wa_date — date ONLY, and deliberately on `main` only (2026-09-01 redesign).
        #
        # Why it exists: the nightly hot->history migration selects by date window
        # (`WHERE date >= ? AND date < ?`). Without this index that plan is a full
        # `SCAN war_attacks` — verified via EXPLAIN QUERY PLAN — over a table that now holds
        # ~52M rows and will settle around ~75M under 60-day retention. idx_wa_clan_date
        # (clan_tag, date) cannot serve a date-only range because clan_tag is the leading
        # column. It was survivable while the migration walked whole months from the low end
        # of the id range; it is not survivable for a thin nightly date slice, because
        # backfill inserts old-date rows at HIGH ids, so an id-ordered scan reaches them last.
        #
        # Why NOT on `history`: the migration only ever INSERTs into history and never selects
        # from it by date; there are no history date-only filters anywhere in the codebase.
        # Building it there would cost 15-40 min for ~103M rows, buy nothing, and — combined
        # with this build — overrun initialize_database()'s 1800s watchdog and fail startup.
        # The resulting main/history index-set asymmetry is safe: Cardinal Rule 1 is about
        # COLUMN parity (positional SELECT * corruption across schemas); an index difference
        # cannot corrupt data. See also _WAR_ATTACKS_SECONDARY_INDEX_DDL, which deliberately
        # does NOT list this index.
        #
        # First build is ~5-15 min on ~52M rows; same safety argument as
        # idx_wa_player_tag_date above (initialize_database() runs before any concurrent
        # writer exists). Every restart after the first is a cheap IF-NOT-EXISTS check.
```

## clashcontrol/db_manager.py:2027

Anchor: `logging.info("[DB-SCHEMA] Verifying player_name_search / player_name_fts tables...")`

```python
        # ── player_name_search / player_name_fts: SQLite-backed name search (2026-08-17,
        # CWL_PROD_PERFORMANCE_FIX_PLAN.md P2 Step 11) — replaces the in-memory
        # CACHE.player_name_index O(n) Python-side scan (millions of entries on PROD) with
        # SQLite-backed lookups, kept incrementally in sync by the same writers that maintain
        # player_name_index (_upsert_player_name_index_in_conn / update_player_name_index_sync).
        # Two tables, two different jobs:
        #   - player_name_search: a plain table (PK on player_tag) for the guest search's `#`
        #     tag-PREFIX mode — a `player_tag >= ? AND player_tag < ?` range is index-backed on a PK's own B-tree,
        #     no FTS needed for a prefix match. name_lower is carried for consistency/future use
        #     but deliberately has no separate index: substring matching (what an index on
        #     name_lower could NOT accelerate anyway — LIKE '%needle%' can't use a b-tree index)
        #     is FTS5's job below, so a name_lower index here would just be write-cost with no
        #     matching read ever using it.
        #   - player_name_fts: FTS5 with the trigram tokenizer for actual name-SUBSTRING search
        #     (search_player_names, /whois) — feasibility-gate-confirmed available on both DEV
        #     (SQLite 3.50.4) and PROD (SQLite 3.45.2) via a live runtime probe over SSH, see this
        #     step's own status note in the plan doc. `player_tag UNINDEXED` (NOT the plan's own
        #     draft `UNPREFIXED`, which doesn't exist as an FTS5 column option — verified
        #     2026-08-17, `CREATE VIRTUAL TABLE ... fts5(player_tag UNPREFIXED, ...)` raises
        #     "unrecognized column option") excludes player_tag from the full-text index (we only
        #     ever search by name, never by tag substring) while still storing/returning it.
        #     Trigram tokenization requires >=3 characters to match anything at all (verified
        #     empirically) — search_player_names()'s own minimum-length guard accounts for this.
```

## clashcontrol/db_manager.py:2901

Anchor: `await self._conn.execute("""`

```python
        # The shared roster itself — mirrors cwl_signups' shape but keyed by shared_clan_id, not
        # event_id, so it's visible identically from every attached guild's board.
        #
        # `status` and `assigned` are DELIBERATELY separate columns, never conflated (2026-08-16,
        # live-testing feedback, project owner's spec, verbatim: "Confirmation status and
        # assignment status should be treated completely separate. the one has a totally
        # different meaning logically than the other! ... The symbols in the player tile should
        # exclusively reflect confirmation status. The assignment status is obvious to the user
        # from the column the player tile appears in."):
        #   - `status` (pending/confirmed/declined — 'withdrawn' is legacy-only, no longer written
        #     anywhere) is PURELY the player's own genuine response — set ONLY by
        #     set_cwl_shared_clan_player_status_sync (db_manager.py), which
        #     never touches `assigned`. Nothing an assignment/placement decision does may ever
        #     alter it, for the same reason auto-assigning a player into a clan on the "Manage
        #     Enrollment" board never flips their `cwl_signups.status` to 'confirmed' either.
        #   - `assigned` (0/1) is PURELY "is this player currently placed in THIS clan's column" —
        #     set ONLY by set_cwl_shared_clan_player_assignment_sync, which never touches `status`.
        #     Drag-and-drop and the auto-assign seed both write only this column.
        # The original design ("one clan per shared_clan_id, so status='confirmed' IS the
        # assignment — no separate assignments table needed") conflated the two into one column,
        # which is exactly what caused every auto-assigned player in a freshly-added shared clan
        # to show the ✓ Confirmed badge despite nobody having actually responded — a machine
        # guess and a real human confirmation are not the same fact and must never share storage.
```

## clashcontrol/db_manager.py:3014

Anchor: `await self._conn.execute("""`

```python
        # Global, cross-guild CWL player status (2026-08-18, CWL_ENROLLMENT_PLAYER_POOL_REDESIGN_
        # PLAN.md, rule h, project owner's spec: "a normalized data model") — one row per
        # real-world player per CWL season, independent of which guild(s)/clan(s) currently pool
        # them. `cwl_signups.status` and `cwl_shared_clan_players.status` remain per-event/
        # per-shared-clan READ-optimized mirrors (unchanged read paths); this table is the single
        # source of truth for two independent facts, following the exact same "never conflate"
        # discipline as cwl_shared_clan_players' own status/assigned split above:
        #   - `dm_sent` — has ANY guild already sent this player the enrollment DM this season?
        #     Must survive a guest player being removed from one guild's pool then re-added later
        #     (rule g/h), so it is NOT derived from cwl_signups row existence — written ONLY by
        #     mark_cwl_player_dm_sent_sync, which never touches `status`.
        #   - `status`/`responded_at` — the player's own genuine confirm/decline response, fanned
        #     out to every guild's local mirror the moment it changes (propagate_cwl_player_
        #     response(), QBdiscocmdshelper_cwl.py) — written ONLY by
        #     set_cwl_player_response_status_sync, which never touches `dm_sent`.
        # `dm_sent_via_*`/`responded_via_*` are audit-only, deliberately NOT foreign keys (same
        # rationale as cwl_signups.origin_shared_clan_id) — the event/guild that first sent the DM
        # or recorded the response may later be deleted (Delete Season) without this global record
        # needing to be touched or cascaded, EXCEPT when the row is entirely attributable to that
        # one event (its DM was sent via this event, and it was never responded to via any OTHER
        # still-existing event) — delete_cwl_event_sync() explicitly clears exactly that subset
        # (2026-08-19 fix, live bug report: deleting a season and starting a new one for the same
        # season string left dm_sent=1 standing for every pooled player, so the new event's Start
        # Enrollment silently DMed nobody). A row whose response came via a DIFFERENT, still-live
        # event (cross-guild shared clan) is untouched — that dedup must still survive.
        # `dm_sent_via_message_id`/`dm_sent_via_channel_id` (2026-08-19) — the actual DM message
        # this was sent as, so a deleted event's now-orphaned DMs (dead Confirm/Opt Out buttons)
        # can be retracted; see delete_cwl_event_sync()'s caller (CwlDeleteSeasonConfirmView.
        # _on_confirm, ui_cwl_roster.py) for the cleanup itself.
```

## clashcontrol/ui_cwl_roster.py:1373

Anchor: `self._lock = asyncio.Lock()`

```python
        # Serializing lock (2026-08-29, two live bug reports against this same mechanism):
        #
        # 1) Removing a coordinator via the picker's own chip "x" then immediately clicking Save
        #    could persist the PRE-removal selection — this view originally had zero guards on
        #    any handler, the exact class of bug Pitfall 49 (COPILOT_PITFALLS_COOKBOOK.md)
        #    documents: a fast second click starts running while a still-in-flight first one
        #    hasn't yet written its own state change, so Save's read of self.coordinators_by_clan
        #    races ahead of the removal's write to it.
        #
        # 2) The first fix used a busy-bool that DROPPED (silently deferred, no state change) any
        #    interaction arriving while another was mid-flight. That created a worse bug: a live
        #    report showed 3 users getting picked, Save reporting success, but only 1 actually
        #    persisted — the 2nd/3rd selection's own change-event arrived while the first was
        #    still being processed, got dropped entirely, and Discord's client kept showing the
        #    (never confirmed) 3-chip state client-side since our response never corrected it.
        #    The CWL_COORDINATOR_LIMIT clamp below never even ran for that dropped event.
        #
        # A lock fixes both without losing any event: every handler awaits the lock instead of
        # bailing out, so a second click still runs — just after the first one finishes — and
        # Save always reads state only after every earlier-queued mutation has actually applied.
```

## clashcontrol/web_bridge.py:607

Anchor: `participating_clan_tag_set = set(participating_clan_tags)`

```python
    # A local assignment pointing at a clan tag that ISN'T currently a column here needs to be
    # told apart (2026-08-19, live bug report: unchecking Hohenloher Land — a plain guest clan
    # tracked by no other guild — rendered its 41 members in the "Assigned to other Guild"
    # pseudo-column even though no other guild is involved at all). Two real cases can produce
    # this: (1) a genuinely cross-guild SHARED clan — even one this guild just detached from via
    # detach_guild_from_shared_clan_on_deactivation, which deliberately mirrors that state into a
    # local row so the player doesn't vanish (see that function's own "Orphaned-assignment
    # preservation" comment) — where "Assigned to other Guild" is the correct, real label; (2) a
    # clan this guild simply UNCHECKED via the plain Configure Participating Clans checkbox, which
    # is purely cosmetic and leaves cwl_assignments untouched (rule f,
    # CWL_ENROLLMENT_PLAYER_POOL_REDESIGN_PLAN.md) — no other guild is involved, so the dormant
    # local row must not be surfaced as if one were; the player should render as Unassigned until
    # the clan is re-checked, at which point the untouched row brings them straight back.
    # get_cwl_shared_clan_sync is the same "is this REALLY a cross-guild clan" signal used
    # throughout this feature (e.g. _prepare_and_save_clan_config_sync above).
    # A local assignment pointing at a clan tag that ISN'T currently a column here needs to be
    # told apart (2026-08-19, live bug report: unchecking Hohenloher Land — a plain guest clan
    # tracked by no other guild — rendered its 41 members in the "Assigned to other Guild"
    # pseudo-column even though no other guild is involved at all). Two real cases can produce
    # this: (1) a genuinely cross-guild SHARED clan — even one this guild just detached from via
    # detach_guild_from_shared_clan_on_deactivation, which deliberately mirrors that state into a
    # local row so the player doesn't vanish (see that function's own "Orphaned-assignment
    # preservation" comment) — where "Assigned to other Guild" is the correct, real label; (2) a
    # clan this guild simply UNCHECKED via the plain Configure Participating Clans checkbox, which
    # is purely cosmetic and leaves cwl_assignments untouched (rule f,
    # CWL_ENROLLMENT_PLAYER_POOL_REDESIGN_PLAN.md) — no other guild is involved, so the dormant
    # local row must not be surfaced as if one were; the player should render as Unassigned until
    # the clan is re-checked, at which point the untouched row brings them straight back.
    # get_cwl_shared_clan_sync is the same "is this REALLY a cross-guild clan" signal used
    # throughout this feature (e.g. _prepare_and_save_clan_config_sync above).
```

## clashcontrol/web_bridge.py:2632

Anchor: `def _check_and_upsert_sync() -> Optional[str]:`

```python
    # Race condition 1 (2026-08-19, guest-player provenance feature, project owner's spec):
    # reject an individual add if the player's LIVE current clan is already a guest clan on this
    # event's roster — they're already in the pool via that clan (rule f), so a second,
    # individual add would be redundant and would wrongly make them independently removable.
    #
    # Race condition 2 (2026-08-20, live bug report, project owner: guest-inviting a player
    # individually while they were already deliberately placed in a DIFFERENT guild's own CWL
    # roster this season left them showing as plain Unassigned here — nothing at all like the
    # "Assigned to other Guild" treatment a shared-clan conflict already gets. An individual
    # guest-player invite is a completely separate code path from a guest CLAN and never gets
    # cwl_shared_clan_players' cross-guild conflict machinery; without this check, dragging them
    # into a column here would then give them a SECOND, fully independent placement in a second
    # guild's roster for the same season — something real CWL rules never allow, and something
    # this guild has no authority to silently resolve on another guild's behalf. Blocked here
    # (not silently evicted from the other guild) for the same reason a locked local assignment
    # elsewhere is never silently overridden either — see find_cwl_player_private_placement_in_
    # other_guilds_sync's own docstring.
    # asyncio.to_thread()-wrapped as one atomic unit (2026-08-16, Pitfall 26,
    # COPILOT_PITFALLS_COOKBOOK.md) — this bridge handler shares the bot's event loop with the
    # Discord gateway/interactions (see module docstring), so a sync DB call made directly here
    # would freeze the whole bot exactly like an un-wrapped Discord interaction callback would.
```

## Build 225 (2026-12-13)

Blocks shortened when `repo_rules.py comments` introduced the 20-line limit. The two
ClashControl.py blocks (`_post_cycle_cleanup`) also described the withdrawn per-cycle GC policy.

### ClashControl.py:3115

```python
            # Memory management: evict expired clan-cache entries and recover
            # GC pressure.  Both operations are offloaded to a thread because
            # clear_expired() iterates 3000+ entries with datetime comparisons
            # and gc.collect() — while normally fast — becomes CPU-heavy when
            # tracemalloc is active (every freed object's trace is deallocated).
            # Running them on the event loop risked starving discord.py's heartbeat.
            #
            # NOTE ON asyncio.to_thread() AND THE GIL: offloading to a worker
            # thread only lets discord.py's heartbeat *task* stay scheduled while
            # this function runs — it does NOT make gc.collect() itself non-blocking.
            # gc.collect() is a single atomic C call: CPython does not release the
            # GIL while it runs, so for its whole duration NO other thread (incl.
            # the event-loop thread) can execute Python bytecode. A full gc.collect()
            # (generation 2) walks every long-lived object in the process — which on
            # this bot includes the entire CACHE state (clan caches, war caches,
            # user accounts, etc., easily hundreds of thousands of objects) — and
            # was regularly measured taking 1s+ on the server-machine CPU, effectively freezing
            # the whole bot (including Discord command handling) for that long even
            # though it "runs in a thread".
            #
            # FIX: collect only generations 0+1, not the full gen-2 sweep.
            # aiohttp ClientResponse has __del__, so response body buffer chunks
            # (74B × 5M+ per cycle = 361 MB) survive gen-0 GC and get promoted to
            # gen-1 during the cycle. gc.collect(0) skips gen-1 entirely, causing
            # those buffers to accumulate unreleased across cycles (see changelog
            # 2026-05-xx). gc.collect(1) collects gen-0 AND gen-1 — which reclaims
            # those buffers exactly like a full collect would — while skipping the
            # expensive gen-2 walk of the bot's long-lived CACHE state. Python's
            # automatic generational GC (still enabled, default thresholds — never
            # disabled in this codebase) continues to run real gen-2 sweeps on its
            # own schedule, so genuine long-lived reference cycles are still
            # collected; they just aren't force-walked on every single cycle.
```

### ClashControl.py:3157

```python
                # OFF by default since 2026-09-08 (tracker #0106) — this call was the leak.
                #
                # It was introduced 2026-09-04 as "the ONLY thing reclaiming the ~300K cyclic
                # objects coc.py's war graph produces each cycle". It did reclaim those. What
                # was missed is that CPython PROMOTES every survivor to the next generation on
                # each collection: fired here at cycle end, with this cycle's war population
                # still live, it promoted ~20k survivors per cycle into generation 2 — which,
                # with automatic collection disabled, nothing then drained until 03:00 UTC.
                # Confirmed by experiment on 3.14.7: once promoted, an object is invisible to
                # every later gc.collect(1) (they free 0 in 0.0ms); only gc.collect(2) frees it.
                #
                # With automatic collection re-enabled and threshold0 raised (see [GC-POLICY]),
                # CPython reclaims this on its own schedule and nothing accumulates, so this
                # call is not merely unnecessary — running it actively re-creates the problem.
                # Kept behind a flag purely so the old behaviour can be A/B'd without an edit.
```

### clashcontrol/QBdiscocmdshelper_cwl.py:2516

```python
    # Orphaned-assignment preservation (the other direction). One of THIS guild's players
    # drag-assigned INTO the shared clan lives only in cwl_shared_clan_players, never in this
    # guild's cwl_assignments (handle_post_cwl_enrollment_assign's shared-destination branch clears
    # the local row). Once the clan stops being a column here, nothing would resolve that player's
    # assignment again and they would vanish from the board. So every confirmed shared-roster player
    # gets a local cwl_assignments row still pointing at clan_tag, the same thing a never-shared
    # guest clan keeps for free, which the board shows as "Assigned to other Guild"
    # (enrollmentBoard.ts). The signup half is stamped via
    # mark_cwl_signup_as_shared_clan_guest_sync, so purge_orphaned_shared_clan_guests_sync cleans
    # the local copy once the owning guild reassigns the player. Only local mirrors are written; the
    # shared roster itself is never touched.
    #
    # Rules, all from the owner's spec:
    # - Only source == 'admin_override' players get a NEW mirror row. Nothing is deleted for anyone
    #   else: an Uncheck + Save is purely cosmetic for the pool (rule f,
    #   CWL_ENROLLMENT_PLAYER_POOL_REDESIGN_PLAN.md); only the explicit Remove button
    #   (remove_cwl_guest_clan) deletes local pool rows.
    # - The mirror is written as assignment_source="admin_override"/locked=True, the same values a
    #   real drag-and-drop placement has, because
    #   _cleanup_local_pool_for_plain_clan_deactivation_sync (run by Remove right after this)
    #   preserves only rows with exactly those values. Anything softer would be thrown away again
    #   immediately.
    # - A shared player who is a CURRENT member of clan_tag is skipped (members_by_tag, computed
    #   above): they were never rightfully in this guild's pool. This is the only write path of the
    #   mirror, and the Remove cleanup never runs on a plain Uncheck, so the check has to be here.
```

### clashcontrol/config.py:190

```python
    # --- SQLite memory budget (tracker #0106) -----------------------------------------------
    # Governing constraint: the server-machine's swap lives on its HDD, not on the SSD that holds
    # the DB, so a swapped-out page costs ~10 ms to fault back while a dropped DB page costs ~100 us
    # to re-read: never let the box need to swap.
    #
    # That makes the two knobs non-intuitive:
    # - cache_size is anonymous memory SQLite malloc()s; under pressure it can only go to swap.
    #   Dangerous: keep it modest.
    # - mmap_size maps clean, file-backed pages the kernel simply drops and re-reads; they never
    #   swap, and a page exists once in RAM instead of twice (SQLite cache + OS page cache). Safe:
    #   keep it generous, but bounded to roughly the hot working set. A large, actively referenced
    #   mapping makes file pages look hot and, at the default vm.swappiness, pushes reclaim toward
    #   swapping the Python heap instead. Lowering vm.swappiness on the server-machine is what would
    #   allow higher ceilings.
    #
    # Sizing per schema:
    # - main (24.5 GB, 16 KB pages) carries all per-cycle writes (war_attacks: 57M rows, 7 indexes).
    #   The interior B-tree nodes those inserts walk (~40-50 MB) are served from the mapping, so
    #   cache_size only has to hold a batch's dirty pages.
    # - history (35.3 GB, 4 KB pages) is outside the per-cycle write path (nightly migration plus
    #   user-command reads), so it gets the smaller share of both budgets.
    #
    # Anonymous total: (32 + 8) MB x 9 connections = ~360 MB. Mapped pages are shared by all
    # connections, so mmap does not multiply by connection count.
```
