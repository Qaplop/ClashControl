# Update-cycle performance: what actually binds, and what doesn't

Written after a 2026-09-03 CWL-season investigation in which two plausible-looking
"speed up the API layer" changes were deployed to the server-machine and measurably
did nothing. Read this before touching concurrency, throttle, or batch-size knobs.

## The one thing to internalise

**The update cycle is bounded by CPU on the server-machine, not by API throughput.**

The server-machine is a low-power 2-core NAS-class x86 CPU (~2 GHz, no SMT, 10 GB RAM). Python's GIL means the asyncio event loop gets
*one* of those two cores for response parsing, object construction and serialization.
Everything else — `asyncio.to_thread` work, the NAS OS's own services — contends for what
is left.

So the ceiling on Phase 1 is roughly:

```
one core of a ~2 GHz low-power x86  /  per-clan Python work
```

which measured out at **~30 clans/s (median 32 ms/clan)**. No API-side setting can
move that number, because the API was never the queue.

## Evidence (PROD, 2026-09-03)

Two changes were deployed and measured from log timestamps:

| Change | Expected | Actual |
|---|---|---|
| `_FETCH_CONCURRENCY` 20 → 50 | ~2.5x Phase-1 throughput | 25.6 → **23.4 clans/s** (no change) |
| Wall-clock throttler, `throttle_limit` 80 | ~80 req/s sustained | peak ~53 req/s, median ~40 (no change) |

`ms/clan` across ten consecutive cycles spanning both changes: median **31.7**,
mean 35.2, range 24-66. Effectively invariant.

**The decisive measurement is Little's Law.** In-flight = throughput x latency:

| concurrency | throughput | latency/clan | implied in-flight | semaphore |
|---|---|---|---|---|
| 20 | 25.6 clans/s | 0.78 s | 20.0 | 20 |
| 50 | 23.4 clans/s | 2.14 s | 50.1 | 50 |

The semaphore was **100% saturated at both settings** and throughput still did not
rise. Therefore the extra 1.36 s/clan bought by raising concurrency was spent
queueing *inside the process* — on the GIL and the `to_thread` pool — not waiting on
the network. That is the signature to look for: if latency rises in exact proportion
to concurrency while throughput stays flat, the bottleneck is local.

A second, independent calibration: `[CATEGORIZE-TIMING]` does zero API work and takes
a rock-steady **7.2-7.8 s for ~458k clans every single cycle** (~16 us/clan of pure
Python). That figure alone sets a hard per-cycle floor and tells you how fast this
box executes Python.

## Knobs that do NOT help (and why)

- **`_FETCH_CONCURRENCY`** (`ClashControl.py`): raising it adds latency and in-flight memory,
  nothing else. Keep at 20. The comment at the call site records the measurement.
- **`throttle_limit` / the throttler**: the configured 100 req/s was never reached;
  actual peak is ~53. Note there *was* a genuine bug here — upstream
  `coc.BatchThrottler` measures its window with `time.process_time()` (CPU seconds),
  not wall-clock, so `throttle_limit` never meant req/s. `WallClockBatchThrottler` in
  `ClashControl.py` fixes that. But fixing it changed no cycle time, because the gate was
  never what we were queueing on. Keep the fix (it makes the setting honest and will
  matter on better hardware); do not expect throughput from it.
- **Anything that adds parallelism in front of a CPU-bound stage.** On 2 cores with a
  GIL, that is strictly negative.

## Where the real wins are

Ordered by measured cost per cycle. All of these *remove work* rather than
parallelising it — that is the only lever that moves a CPU-bound system.

1. **Per-clan temp-file writes (~2,700/cycle, ~1 per fetched clan).**
   `save_war_object()` serializes and writes a war JSON for every polled clan with no
   content dirty-check, so a clan whose war state has not changed still pays full
   JSON serialization (GIL-held) plus a disk write. A cheap hash/mtime comparison that
   skips byte-identical rewrites would cut the largest single block of per-cycle CPU.
2. **`[CATEGORIZE-TIMING]`: 7.2-7.8 s x ~288 cycles/day = ~35-37 min/day of pure CPU**
   spent re-scanning all ~458k clans. Incrementalising this (only re-evaluate clans
   whose `last_war_update` could plausibly have crossed a threshold) is a large,
   self-contained win.
3. **`to_thread` pool size.** `asyncio.to_thread` uses the default executor, sized
   `min(32, os.cpu_count() + 4)` — which on a 2-core box is **6 threads**, shared by
   every `to_thread` call site (33 in `QBhelperfunctions.py` alone: temp writes, sync
   SQLite reads). These threads are blocked on *disk*, not CPU, so the `cpu_count`
   heuristic is wrong for this workload. An explicit `set_default_executor()` of ~16-24
   would decouple I/O waits from the core count. Low risk, worth measuring.
4. **Phase-3 tail (17-36 s/cycle)** — file moves and DB flush; already batched, but it
   scales with the temp-file population that item 1 governs.

## Follow-up measurements (2026-09-04)

**The to_thread pool change (item 3 above) worked.** At matched write volume — 523 writes
before, 525 after — the Phase-3 tail went **31.5 s -> 23.3 s** and per-write cost
**60.1 ms -> 44.3 ms**, about 26%. The falsifier did not fire, so those writes really are
disk-blocked and a bigger pool decouples them from the core count.

**`cores_busy` first readings.** One cycle measured `wall=92.2s cpu=92.3s cores_busy=1.00`
— one core pinned for 92 seconds straight. That confirms the GIL ceiling is real and
reachable, and that when it happens the aggregate CPU meter reads only ~50% on a 2-core
box, which is easy to misread as "not CPU-bound". But the other cycles measured 0.52-0.56,
and those ran only 193-420 clans — too few to even saturate the fetch semaphore. **The
heavy (2,000+ clan) regime has not been measured yet**; CWL wound down before the
instrumentation landed. Do not treat the CPU-bound story as settled for that regime.

**The categorize loop is NOT where its own wall time goes.** A faithful replay of the loop
against the real ~459K-row clan table costs **~0.15 us/clan** on a dev box; the
server-machine reports **~15.9 us/clan** (7.3 s). A ~5x slower CPU does not explain a 100x
gap, and `await asyncio.sleep(0)` yields measured at 0.3-1.8 ms for all 229 of them. So
optimising the loop body would likely have freed nothing. `[CATEGORIZE-TIMING]` now logs
`cpu=` and `cores_busy=` so the next heavy cycle answers this directly:

- `cores_busy` ~1.0 -> the loop really is computing; the body is worth optimising
- `cores_busy` well below 1.0 -> the elapsed time is the event loop servicing other tasks
  during the yields, and the work must be found somewhere else entirely

**Correction (measured same day):** `[CATEGORIZE-TIMING]` came back at
`cores_busy=0.99-1.00` — one core pinned for the loop's full 7.2-7.7 s. The loop **is**
genuinely CPU-bound and the "it's really the yields" theory above was wrong. The dev-box
profile that suggested otherwise timed only *fragments* of the loop (fast-reject, passive
block, crc32) and missed the per-clan work done for the 152K tracked clans; a faithful
full-loop replay costs 0.78 us/clan, 5x the fragment figure. The remaining dev/PROD gap is
consistent with the server-machine being **memory-latency bound** — walking 458K scattered
dicts through a 2 MB cache on single-channel memory, where the CPU-clock ratio understates
the real penalty.

That distinction matters for *what* to fix: if the cost is dominated by touching 458K
scattered objects rather than by the arithmetic performed on each, the win comes from
**iterating fewer entries**, not from micro-optimising the body. Hence the tracked-clan
index (`track_war_updates=1` is 152,402 of 458,715 — a 67% cut) is worth doing after all,
and the passive-scan throttle (~28% of the loop, measured) is worth having correct.

**Lesson:** profile the *whole* unit of work, not the branches you happen to suspect.
Fragment timings under-measured this loop by 5x and nearly sent a real optimisation to the
bin.

**Second correction (the index was still the wrong instrument).** The tracked-clan index was
built, deployed, measured — and reverted. Like-for-like, both `passive_scan=skipped`:

| build | walks | wall |
|---|---|---|
| full walk | 462K clans | 6.526 s (n=5) |
| tracked index | 150K clans | 6.600 s (n=5) |
| index + memoised per-clan constants | 150K clans | **4.150 s** |

Walking 312K fewer entries saved *nothing*: the fast-reject path is essentially free (one
`dict.get`, a branch, `continue`), and materialising the index-driven item list costs about
what it saves. The entire win came from memoising two per-clan **constants** the tracked
path recomputed every cycle — a regex re-parse of coc.py's Timestamp repr (~63%) and
`crc32(tag) % jitter` (~31%) — plus hoisting an f-string that built a debug message with an
`isoformat()` call on every war-critical clan even at INFO level.

Note the trap in that first table: the initial reading compared a `scan=full` cycle that
also ran the passive scan against a `scan=indexed` cycle that skipped it, and credited the
index with a 15% win that actually belonged to the passive-scan throttle. **When comparing
cycles, hold every other flag on the line constant** — `[CATEGORIZE-TIMING]` prints
`passive_scan=` precisely so this is checkable.

**Generalised lesson:** "touch fewer objects" only pays when the objects you stop touching
were expensive. Measure the per-item cost of the population you intend to skip *before*
building machinery to skip it. Here the skipped population cost ~3.7 us/clan and the
retained one ~43.9 us/clan.

**Watch the cache key.** The memoisation above was first keyed on the raw
`coc.Timestamp` string, which embeds a `seconds_until=` countdown recomputed at every
`str()` — so it missed for every clan that had just been polled, i.e. exactly the ones it
existed to serve. Anything derived from a war object is volatile by default: see
[COPILOT_PITFALLS_COOKBOOK.md](COPILOT_PITFALLS_COOKBOOK.md) Pitfall 55 before keying, hashing, or diffing on it.

## Rule of thumb

Before changing a performance knob, predict the effect **and** state which measurement
would falsify it. Then measure from log timestamps, not from the setting being present
in the log. `[PHASE-1] ... (max N concurrent)` only proves the value was read; the
initial-burst count and `ms/clan` prove whether it did anything.

## A cache whose TTL is shorter than its caller's own gate can never hit

`CoCClanCache` (`clashcontrol/coc_cache.py`) caches `coc.Clan` objects for 280 s soft / 600 s hard,
capped at 1500 entries. Its dominant caller is `fetch_clan_war_data()`, which sits behind a
**`last_checked_via_api` gate of 12 h** (30 min for role clans) held in the DB. That gate is
strictly longer than the cache's hard TTL, so a polled clan is *always* expired by the time
anything could ask for it again. The two layers do not compose — the outer one subsumes the
inner one entirely.

Measured over 12.4 h on the server-machine:

| | |
|---|---|
| API fetches | 56,070 |
| distinct clans | 55,609 |
| fetches per clan | **1.01** |
| clans fetched more than once | 24 |
| refetch gaps inside the 600 s hard TTL | **0** |

Median gap between two fetches of the same clan: **30 minutes**. Nothing came back inside
the TTL, so nothing could have been served from cache. Raising `MAX_COC_CLAN_CACHE_ENTRIES`
would change none of this: the cap is not what evicts these entries, the TTL is, and the
reuse interval is 3x the TTL at its *shortest*. At the cap the cache holds roughly
**100-130 MB** (measured 69-90 KB per cached `coc.Clan` — see the module docstring for why a
"lazy" clan object is not free).

The residual value is the interactive callers — Discord commands, `ui_clan_management`,
`web_bridge`, `guild_role_manager` — which *can* re-request a clan within 600 s. That
population is small, so if it is worth caching at all it is worth caching in something far
smaller than 1500 entries.

**Correction — the 1500 cap invalidated its own evidence.** The measurement above shows
*what the cache did*, not what the workload wants. Smart backdating deliberately schedules a
CWL clan on consecutive cycles around its war boundary (just before the war ends, then just
after), and that is the pattern this cache was introduced for. At a 1500 cap the Phase-1
flood evicted entries within seconds, so that pattern could never be served — a hit rate
taken there measures the eviction policy, not the access pattern.

The cap is now 20000, which cannot bind: occupancy is TTL-bounded at
`clans_per_cycle x (600s / cycle_period)` — ~6.1K entries at the measured 3,053 clans/cycle
and a 300s period, ~10.2K if cycles shorten to 180s. `get_clan()` counts
`hits`/`stale_hits`/`misses` **split by population** (protected vs the rest), and
`[COC-CACHE-CLEANUP]` reports both rates every cycle. A single blended rate would be useless
here: the two populations differ by three orders of magnitude in size, so the larger would
swamp the smaller.

**Read those two numbers before resizing anything, and do not act on a cache experiment
whose own configuration is what the experiment is measuring.**

### Outcome (2026-09-12, tracker #0094): the split rates settled it

With the cap raised so it could not bind, the two populations separated cleanly on PROD:

| population | hits / requests | hit rate |
|---|---|---|
| protected (subscribed / family / CWL-group / their war opponents) | 17 / 93 | **18.3%** |
| other (everything the Phase-1 poll loop streams) | 0 / 11,193 | **0.0%** |

Zero across 11,193 requests is the large clean sample the ticket was waiting for, and it is
what the TTL-vs-gate argument above predicts. `fetch_clan_war_data()` now passes
`store_result=clan_tag in protected_tags`, so the streamed population is fetched and used
but never written. Expected resident effect: ~1,300 entries -> ~120, i.e. roughly 95 MB -> 9 MB.

Two properties make this safe, and both must survive any future edit:

* `store_result` gates only the **write**. Reads are unaffected, so a fresh entry is still
  served if one exists and this can never cost an extra API call.
* It is derived from `protected_tags`, never hardcoded. Hardcoding `False` would stop
  caching the protected population too — the 18.3% one, which is the reason the cache exists.

`MAX_COC_CLAN_CACHE_ENTRIES` is deliberately **still 20000**. With the gate applied,
occupancy is bounded by the protected set rather than by the streamed flood, so the honest
cap is a function of that set's size — which was only logged at DEBUG and therefore invisible
in a PROD log running at INFO. `[COC-CACHE-PROTECT]` is now INFO for exactly that reason.
Size the cap from a season's worth of it, not from a single reading: the protected set grows
during CWL as group members are added, and a cap that binds inside the TTL is what made this
cache useless in the first place.

**Generalised:** before adding or tuning a cache, find the *caller's own* dedup window. A
cache only earns its memory when something asks the same question twice inside its TTL.

---

## Profiling Phase-1 (2026-09-04, build 10): profile the COLD cycle and the WARM cycle — they are different bottlenecks

`PROFILE_PHASE1=<n>` wraps Phase-1's `asyncio.gather` in `cProfile` for the next *n* cycles,
then self-disarms. It is read once at startup from the bot's `.env` (`ClashControl.py` loads it
with `override=True`, so `.env` wins over the shell), so it needs a restart, and the line must be
removed (or set to 0) before the **next** restart, or that restart profiles again. Output per
profiled cycle: `data/logs/phase1_profile_<stamp>.{prof,txt}` plus `[PHASE1-PROFILE]` lines in
the main log. `PROFILE_LEADERBOARDS=<n>` (Build 229) does the same for the leaderboards phase:
`leaderboards_profile_<stamp>.{prof,txt}`, `[LEADERBOARD-PROFILE]` lines; the two can be set
together. Set it to **at least 2**. The first cycle after a restart and the steady
state are not the same workload with a colder cache — they are two unrelated problems, and
profiling only one leads to the wrong fix.

| | Cycle 1 (cold) | Cycle 2 (warm) |
|---|---|---|
| Wall (profiled) | 287.7s | 113.7s |
| `epoll.poll` calls | **840,029** | 7,565 |
| Largest item in the profile | ~418,000 SQLite round-trips | `simple_member()` O(n²), 33% of Phase-1 |

> **Read that last row as "largest in the profile", NOT "largest in reality".** Fixing the
> 418,000 round-trips bought **nothing** measurable — see "The trap" below. Keep that in mind
> for the `simple_member()` row too: it has not been verified against an unprofiled cycle
> either.

### The trap: cProfile's overhead is proportional to CALL COUNT, so it skews the *distribution*, not just the totals

Everyone knows to distrust profiled absolute seconds. The subtler error — made here, on
2026-09-04 — is then trusting the **distribution** and concluding "this is the dominant
cost". It carries exactly the same bias: cProfile charges ~1 µs per call, so code that is
*cheap per call but enormous in call count* is inflated far more than everything around it,
and floats to the top of the profile on that basis alone.

The SQLite storm was almost pure call count: 418,000 round-trips, several Python frames
each. Under cProfile it looked like the dominant cost of the cold cycle. Unprofiled, at
**matched load** (2,061 vs 2,050 clans), removing it moved Phase-1 from **68.5s to 66.0s**
— about 3.6%, inside cycle-to-cycle noise.

**How to avoid it:** a profile ranks *suspects*, it never confirms one. Before claiming any
profiled hotspot is a real bottleneck, confirm it against **two unprofiled cycles at matched
load** — the same clan count, and comparable `Temp writes` / `Finalization` counts from
`[CYCLE-SUMMARY]`. And beware the reverse trap when reading a whole-cycle delta: the cold
cycle in that same comparison went 190.9s → 150.0s, which looks like a huge win and is not
one — the older cycle's post-Phase-3 tail simply did 19 extra CoC API calls and twice the
`[ROLE-SYNC]` work. Attribute a delta to a phase before attributing it to a change.

### Fixed (correctness/robustness, NOT a speed-up): the cold-cycle SQLite storm

`persist_user("UNASSIGNED")` rewrote the entire 5,794-row unlinked-player pool on every
newly-discovered player — ~11,600 event-loop round-trips per save, ~36 saves per cold
Phase-1. Fixed by bulk-querying (`_ensure_clans_exist()`) and `executemany()`:
**17,383 → 13 round-trips**, 1337x, identical writes.

Worth keeping — it removes real work and stops the cost scaling with a pool that only grows
— but **do not cite it as a cycle-time optimisation.** It measured as no improvement.

It does reframe what the CoC clan cache is *for*, though: its main value is not saving API
calls, it is **suppressing this storm** by keeping `_fetch_and_cache()` →
`_update_clan_metadata()` from running. See the cache-sizing discussion above and tracker
#0094.


### Reading a cycle cProfile

Four things will mislead you if you don't correct for them:

1. **cProfile inflates wall time**, worst for high-call-count code (cycle 1 measured
   100.8 ms/clan vs ~29 unprofiled). Trust the *distribution*, never the absolute seconds,
   and never compare a profiled cycle against an unprofiled one.
2. **Each coroutine resumption counts as a call.** `ncalls` on any `async def` is inflated by
   its await count. Anchor real counts on C-level non-coroutines — `put_nowait`,
   `call_soon_threadsafe` — then cross-check the arithmetic closes.
3. **It captures every thread for the whole window**, not just the code you wrapped: on
   Python 3.12+ cProfile is built on `sys.monitoring`, which is process-wide, so
   `asyncio.to_thread` work appears too (verified on 3.14; the PROD profiles contain
   `save_war_object` and `thread.py(run)`). Idle pool workers waiting for work show up as
   `_thread.lock.acquire` self time: that is not a loop stall.
4. **Caller edges across awaits are unreliable**: a resumed coroutine is attributed to
   whatever ran before it. Use per-function cumulative times, not the caller lists.

### `epoll.poll` count is the highest-signal number in the file

Not its time — its **call count**. It equals the number of loop iterations. Two orders of
magnitude above normal means round-trip amplification: something is `await`ing per item over
a data-sized collection. That single number found the storm below; see
[COPILOT_PITFALLS_COOKBOOK.md](COPILOT_PITFALLS_COOKBOOK.md) Pitfall 56 for the full pattern and the fix.

### Fixed (Build 228, tracker #0164): `simple_member()` was O(n²)

`build_war_payload()` used to rescan every opponent attack twice per member (best attack, and
stars conceded). It now builds one `defender_tag → [(stars, attack), …]` index per side
(`index_attacks_by_defender()`), and each member reads only its own list (`defensive_stats()`),
in the same scan order, so the payload is identical (pinned by
`tests/unit/test_war_payload_defensive_index.py`). Offline, unprofiled CPU per war on DEV:
50v50 2.50 → 0.86 ms, 30v30 1.15 → 0.47 ms, 15v15 0.34 → 0.25 ms.

Build 229 removed the remaining O(n²) part: coc.py's `previous_best_opponent_attack` property
rescans the side's attacks for the member's defenses and re-resolves the best attack (a regex
tag correction) once per defense; it was ~30% of the profiled Phase 1 on PROD (2026-12-13).
`previous_best_from_index()` computes the same value from the same index (pinned against the
property, ties included), and `type` is read once (coc.py re-parses two timestamps per read).
Offline, with realistic `bestOpponentAttack` data: 50v50 1.34 → 0.50 ms, 30v30 0.76 → 0.34 ms. The 2026-09 profile's
"`.attacks` rebuilds its list on every access" no longer applies: coc.py 4.0 caches the list
once it is non-empty, and `prime_war_lazy_properties()` primes it.

## Discord unresponsiveness during cycles is gen-2 GC. All of it.

> **Qualified 2026-12-13 (tracker #0163, Build 218):** true for the build-11 data below, but
> not a law. Build 217's stall classifier found a second, NON-GC ~1-2 s per-cycle stall — a
> linear scan of the UNASSIGNED pool in `coc_cache` — fixed in Build 218. Classify every
> stall (§ "Stall diagnostics") before attributing it to GC.

**Settled 2026-09-04 (build 11, unprofiled).** Across two cycles the `[LOOP-LAG]` watchdog
recorded 11 stalls over 500ms. Every one of them is a gen-2 garbage collection, matching to
within the watchdog's own 100ms probe resolution:

| `[GC-AUTO]` pause | `[LOOP-LAG]` stall |
|---|---|
| 0.536s | 0.54s |
| 0.660s | 0.69s |
| 0.731s | 0.74s |
| 0.881s | 0.96s |
| 0.983s | 1.05s |
| 1.198s | 1.25s |
| 1.700s | 1.74s |
| 1.297s | 1.27s |
| 1.550s | 1.57s |
| 1.814s | 1.91s |
| 2.441s | 2.42s |

**11 of 11.** That is identity, not correlation. `p95 = 0.046s` — between collections the
loop is fine. So the longstanding "bot goes unresponsive during update cycles" complaint is
**not** GIL contention, **not** blocking I/O, and **not** any of our own cycle code. It is
the collector, and no amount of `to_thread`-ing or yielding will touch it (GC holds the GIL;
see Pitfall 16).

This is longstanding, not a regression — `[GC-AUTO]` maxima per build: build 2 2.70s,
build 4 5.27s, build 9 5.82s, build 10 5.53s, build 11 2.44s. Several exceed Discord's **3s
interaction ACK deadline** outright.

### Why the existing mitigations don't cover it

The design already anticipates this: `gc.set_threshold(700, 10, 20)` and a startup
`gc.freeze()` (620,316 objects on PROD), plus a nightly `unfreeze → full collect → freeze`.
The gap is *timescale*. The nightly re-freeze exists because "every cycle promotes newly
created long-lived CACHE growth into gen-2, which the one-time startup freeze does NOT
cover" (Issue 3, 2026-08-08) — but the pauses above appeared **7 minutes after a restart**,
within the first two cycles. The growth that makes sweeps expensive happens *inside a
cycle*; a once-a-day release valve is ~24h too slow for it.

### Step 1 (build 12): collection moved onto our schedule (withdrawn)

Build 12 disabled automatic GC and ran `gc.collect(1)` every cycle. On PROD that cost 2.05 s per
cycle instead of the 0.018 s estimated on DEV, and the policy was withdrawn on 2026-09-08 (see
"`gc.collect(1)` per cycle is a promotion pump" below). Two lessons from it still hold:
**relocating a stall is not removing it** (the sleep window is when users interact), and
**`gc.freeze()` is for genuinely permanent objects only**, never per-cycle churn. Full write-up:
[clashcontrol/docs/history/PERFORMANCE_TUNING_HISTORY.md](history/PERFORMANCE_TUNING_HISTORY.md).

### The real fix: stop creating garbage that needs collecting (build 14)

Scheduling the collection better still left a **2.0s** stop-the-world pause per cycle
(508,769 objects at ~240K objects/s on this box — dev extrapolation had predicted 0.1s; the
70x gap is the same memory-latency wall documented for the categorize loop, not a CPU-clock
gap). Rescheduling a 2s stall is not removing it.

**Why the garbage exists.** coc.py's war graph is cyclic by construction:

| Back-reference | Points to |
|---|---|
| `WarClan._war` | the `ClanWar` |
| `ClanWarMember.war` / `.clan` | the `ClanWar` / its `WarClan` |
| `WarAttack.war` / `.member` | the `ClanWar` / its `ClanWarMember` |
| `ClanWarMember._best_opponent_attacker` | another `ClanWarMember` |

Nothing in a war graph is reachable-but-unreferenced, so **refcounting can never free one** —
every war survives until a sweep walks it. Measured on real `coc.ClanWar` objects: 132
sweep-only objects for a 15v15; PROD averages ~195/clan across ~2,600 clans, which is exactly
the 508,769 observed.

**The fix.** `release_war_object()` (`QBhelperfunctions.py`) severs those back-references once
the graph's last consumer is done, making it acyclic so it dies on the last reference drop and
never reaches the collector. Measured: sweep-only garbage **2,640 -> 0**, and build+drop got
*faster* (2.2ms -> 1.2ms per 20 wars), because immediate refcount release beats deferred
collection.

Called from Phase 3 in a `finally` around `process_clan_war_data()` — the last thing that
*navigates* the graph. The war object's full lifetime is: built in `fetch_clan_war_data()`,
returned inside `{'war_obj': ...}`, read for `.end_time` by the backdate check, then consumed
by Phase 3. Exactly two consumers, both verified.

**The safety contract** (pinned by `tests/unit/test_release_war_object.py`): scalar fields
(`state`, `end_time`, `start_time`, `team_size`) and `.clan` / `.opponent` survive — the
backdate check depends on it. What dies is *navigation*: `member.war`, `member.clan`,
`attack.war` and `attack.member` become `None`. **Add a consumer that walks upward from a
member or attack and you must move the call, not weaken it.** Only materialised state is
touched (`_cs_members` / `_attacks`, never the public lazy properties), so a war whose members
were never iterated is not built just to be torn down.

Those tests deliberately use real `coc.ClanWar` objects. The question under test is which
references coc.py *actually* holds; a mock would confirm whatever we assumed, and would keep
passing after a coc.py upgrade added a back-reference while the pause silently returned.

**The general lesson:** when a GC pause is the problem, the question "when should collection
run?" is usually the second-best one. Ask "why is this garbage collectable-only at all?"
first — an object graph that refcounting can free costs nothing to release, at any time.

### Slicing the collection (build 17): make the remaining pause invisible instead of chasing it

Build 14 verified on PROD: `freed=` 472,450 -> 103,687 (**-78%**), `gc_collect` 1.976s ->
1.135s, `[LOOP-LAG]` max 1.94s -> 0.93s, p95 0.031s. Good, but not invisible.

Two facts decided what came next:

1. **The remaining garbage is `coc.Clan`, not `ClanWar`.** 103,687 / **155 objects per clan
   graph** = ~669 clan graphs per cycle, from `coc_clan_cache`. `coc.Clan` is cyclic for the
   same reason `ClanWar` is — `ClanMember.clan` back-references the clan.
2. **Severing them would be dangerous.** Unlike war objects, cached clans are *handed to
   callers* and live up to 600s. `release_war_object()` was safe only because a war's lifetime
   was traceable to two consumers. A cached clan's is not, and a severed object still held by a
   caller is exactly the kind of bug that surfaces far from its cause.

So the fix is not to remove the remaining garbage but to make collecting it invisible. Cost
per object rose 4.2us -> 10.9us as garbage fell, which says the sweep is dominated by what it
**walks** (the live young generation), not by what it frees. Collecting more often, in smaller
slices, shrinks the young generation each pass:

| slice interval | collects | max pause | total GC |
|---|---|---|---|
| one collect at cycle end | 1 | 0.0102s | 0.0102s |
| every 1000 | 3 | 0.0034s | 0.0091s |
| **every 500** | **6** | **0.0018s (5.8x lower)** | **0.0093s** |
| every 300 | 9 | 0.0027s | 0.0096s |
| every 100 | 27 | 0.0058s | 0.0117s |

Total GC time goes *down* slightly — dead objects stop being re-walked by later passes. And
**every-100 is worse than every-500**: per-call overhead dominates once slices get too small.
The interval is tuned, not arbitrary; re-measure before changing it (`GC_CHUNK_EVERY`).

`maybe_chunk_collect()` is called per clan from Phase 1 and Phase 3, on one shared counter.
Scaling PROD's 1.135s by ~5 lands **~0.2s** — under the `[LOOP-LAG]` warn threshold and 15x
under Discord's ACK deadline.

**Why mid-cycle collection is safe here when the automatic collector was not.** This looks like
a reversal, and is not: the automatic collector's problem was **generation depth**, not timing.
Its gen-2 sweeps walked the entire heap. `gc.collect(0)` is shallow, and the in-flight
population is semaphore-bounded (~50 clans), so each slice walks almost nothing live. Measured:
no gen-2 backlog growth across cycles, so promoted survivors do not accumulate. An earlier
version of this analysis rejected mid-cycle collection outright on the promotion argument —
that was wrong, and measurement is what corrected it.

### Build 17 result: the remaining pause is walking LIVE objects, and neither fix touches it

Slicing cut end-of-cycle garbage 76% (`freed=` 103,687 -> 24,996) and the pause did not move
(`gc_collect` 1.135s -> 1.292s, `[LOOP-LAG]` max 0.93s -> 1.22s; load differed ~20%, so per
clan it is 0.597 -> 0.565 ms — roughly neutral. Two cycles each, do not over-read).

The arithmetic settles where the time goes: at the ~240K objects/s this box measures, freeing
25K objects should cost ~0.10s. It costs ~1.29s. **~1.2s of the pause is walking LIVE
young-generation objects.**

That is a floor neither of today's fixes can lower. `release_war_object()` acts after Phase 3;
slicing removes only dead objects. The live population is the ~2,300 `coc.ClanWar` objects held
in `fetch_results` from the gather until each one's turn in Phase 3 — exactly what
[plans/tracker-0009-phase1-war-payload-retention.md](../../plans/tracker-0009-phase1-war-payload-retention.md) removes. **That plan is now the next real
lever on Discord responsiveness**, not just on memory. (Date-gated: not before 2026-09-11.)

**Method warning — dev simulation has mispredicted this box twice, both times optimistically:**

| Predicted (dev) | Actual (PROD) |
|---|---|
| per-cycle collect 0.018s | **2.050s** (70x) |
| slicing cuts max pause 5.8x | **no improvement** |

PROD is Linux on a low-power NAS-class CPU with single-channel memory; dev is Windows on a fast desktop.
Allocator, memory latency and platform all differ. Object **counts** measured on dev transfer
(155 per clan graph, 132 per war — structural). **Timings do not.** Treat a dev-measured GC
duration as a hypothesis until PROD confirms it.

### Also fixed: `gc.set_threshold(700, 10, 20)` was inoperative-to-harmful on Python 3.14

That call (2026-08-17) was written against Python <=3.11, whose default really was
`(700, 10, 10)`. **Python 3.12 raised the gen-0 default to 2000**, so on 3.14 it was silently
*lowering* gen-0 and tripling how often it ran — 1,214 gen-0 collections vs 425 for the same
workload — while buying nothing. And 3.13 replaced the three-generation collector with an
incremental one, so the gen-2 multiplier no longer gates full sweeps either (measured:
threshold2 of 20 vs 1000 produced the same gen-2 count). Both halves were dead.

**Rule:** never carry a `gc.set_threshold()` call across a Python upgrade without re-measuring.
The defaults *and* the collector have both changed since 3.11.

---

## Memory pressure looks exactly like a CPU problem — until you read `cores_busy` (2026-09-07)

The single highest-signal diagnostic on this box. When PROD slows down, the first question is
**"did wall time rise while CPU time stayed flat?"** — because that one comparison separates the
two failure modes that otherwise look identical in the logs.

`[CYCLE-END] [CPU] wall=Xs cpu=Ys cores_busy=Z` already logs both. Read it:

| Pattern | Meaning |
|---|---|
| wall up, cpu up, `cores_busy` steady | genuinely more work — profile the phase |
| wall up, cpu **flat**, `cores_busy` **collapses** | the process is **blocked**, not computing |

On 2026-09-07 the second pattern appeared for the first time and was unmistakable:

| time | RSS | wall | cpu | cores_busy | `get_active_wars` | active_wars |
|---|---|---|---|---|---|---|
| 16:44 | 6671 MB | 170.9s | 108.0s | 0.63 | 3.3s | 22,364 |
| 16:53 | 6589 MB | 381.6s | 118.5s | **0.31** | **151.0s** | 22,289 |
| 17:20 | 6640 MB | 848.7s | 186.5s | **0.22** | **416.9s** | 22,759 |
| 17:44 | 6576 MB | 1241.8s | 242.0s | **0.19** | **626.1s** | 23,244 |

`_get_active_wars()` is documented zero-I/O — it walks `CACHE.in_war_clan_tags` /
`temp_war_metadata` / `temp_war_stats` and touches no file. It got **190x slower on the same
amount of work** while the CPU sat idle. Categorizing 465k clans took **144.7s wall for 5.8s of
CPU** (`cores_busy=0.04`). A gen-1 `gc.collect()` took **502s** freeing the same ~20,000 objects
it frees every cycle. Nothing in Python got slower; the memory those walks touch stopped being
resident.

**RSS was flat (6.67 → 6.58 GB) across the whole collapse.** That is the tell that it is not the
bot growing — it is the kernel reclaiming the bot's pages. The box has **10 GB total**; the bot
was using 6.5–8.4 GB of it and the NAS reported 94%.

### Why this freezes Discord too, not just the cycle

**A Python thread that takes a major page fault holds the GIL while it blocks on disk.** So
thrashing does not merely slow the faulting thread — it stops the entire interpreter, including
the asyncio event loop and the Discord heartbeat. That is the mechanism behind
`[LOOP-LAG] Event loop stalled 21.22s`. Do not go looking for a blocking call in the event loop
when the stalls correlate with memory pressure; there isn't one.

### It compounds — two feedback loops turn a slowdown into a runaway

1. Longer cycle → more garbage accrued before the per-cycle gen-1 collect → the collect scans
   more → longer cycle. (`freed=` went 20k → 414k → 568k.)
2. Longer cycle → more clans cross their 22 h recheck deadline → Phase-1 batch grows
   (2,028 → 6,592 clans) → longer cycle.

Cycle duration went 170s → 381s → 484s → 849s → 1242s and did not recover on its own. **Once
`cores_busy` drops below ~0.4 with flat CPU, the run will not recover without intervention.**

### The cause here: DB cache tuned for the storage PROD no longer has

`mmap_size=8 GB` and `cache_size=64 MB` were set on **all 9 connections** (1 async + 8 pooled),
**per schema**, against a **25 GB main + 36 GB history** DB. Those values were chosen when the
DB lived on spinning NAS disks, where a ~10 ms seek justified spending almost any amount of RAM
to avoid it. The DB now lives on an **eSATA SSD** (~50–100 µs random read) — the penalty they
insure against fell ~100x while their cost did not move.

The decisive detail is *not* the size, it is the **kind** of memory:

> mmap'd DB pages are **file-backed but charged to this process's RSS**. Under pressure the
> kernel will swap out **anonymous** memory — the Python heap — to keep serving them. For a bot
> whose entire working set *is* the heap, that is exactly backwards.

At `mmap_size=0` (SQLite's own default) the OS still caches the DB through ordinary `read()`;
those pages simply become reclaimable instead of pinned to us. Now config-driven:
`CONFIG.db_mmap_size_mb` / `db_cache_size_mb` / `db_pool_size`, env-overridable as
`DB_MMAP_SIZE_MB` / `DB_CACHE_SIZE_MB` / `DB_POOL_SIZE`.

**Rule:** storage-latency-derived tuning is only valid for the storage it was measured on.
Re-derive every RAM-for-I/O trade after a disk change, and prefer knobs whose memory the kernel
can reclaim over knobs that pin memory to the process.

### Corollary: per-connection settings multiply

`cache_size` is **per pager**, and it does **not** inherit across `ATTACH` — the history schema
needs its own statement. `mmap_size` *does* propagate to subsequently attached databases. Both
multiply by connection count. One helper (`db_manager.db_memory_pragmas()`) now owns all four
call sites; four hand-maintained copies of the same literal is how 8 GB × 9 connections × 2
schemas went unnoticed for weeks.

### The DB cache strategy, and why the intuitive version is backwards (2026-09-07)

**The governing constraint is not the SSD — it is where swap lives.** PROD's DB sits on an
eSATA Samsung SSD, but the NAS's **swap file is on the HDD root volume**. So:

| Reclaim path | Cost |
|---|---|
| Drop a clean DB page, re-read from SSD later | **~100 µs** |
| Swap an anonymous page out to HDD, fault it back | **~10 ms** |

A ~100× gap. Every tuning decision follows from one rule: **never give the kernel a reason to
swap.** A colder cache or a slower query is cheap next to a single HDD swap-in — and once the
box starts swapping, the GIL-holding-page-fault effect above freezes the whole process.

That rule sorts SQLite's two memory knobs, and **the sort is counter-intuitive**:

| Knob | Memory kind | Under pressure | Verdict |
|---|---|---|---|
| `cache_size` | `malloc`'d → **anonymous** | Reclaimed only by **writing to HDD swap** | **dangerous** |
| `mmap_size` | clean → **file-backed** | **Dropped**, re-read from SSD. Can never swap | **safe** |

So the budget goes to **generous `mmap`, modest `cache_size`** — not the reverse. Two further
reasons `mmap` wins on a RAM-starved box:

- **It avoids double-caching.** A page read through the mapping exists **once** in RAM. With
  `mmap_size=0`, `read()` copies it into SQLite's private cache *on top of* the OS page cache —
  **two copies of every page**.
- **It does not multiply across connections.** Nine connections mapping the same file share the
  same physical pages; only address space multiplies (which is free, and is why `VMS` reads
  ~47 GB). `cache_size`, being private per connection, **does** multiply — it is the one that
  must be counted × `db_pool_size`.

> **The trap that caused the incident:** RSS counts a shared physical page once per mapping that
> has faulted it in, so nine mappings make RSS look ~9× worse than the real memory cost. Do not
> reason about mmap pressure from RSS alone — it over-reports mapped pages and under-reports the
> anonymous memory that actually matters.

**But bound it anyway.** The old `mmap_size=8 GB` against 24.5 GB + 35.3 GB let SQLite map
arbitrarily much of the corpus, and a large *actively-referenced* mapped set looks hot to the
kernel — which, at the NAS OS's default `vm.swappiness`, biases reclaim toward swapping anonymous
memory (the Python heap) instead. Bounding to roughly the hot working set keeps the benefit
without handing reclaim that excuse.

**Per-schema, because the two schemas do different jobs:**

| | `main` | `history` |
|---|---|---|
| Size / page size | 24.5 GB, 16 KB | 35.3 GB, 4 KB |
| Role | **every per-cycle write** | nightly migration + user-command `UNION ALL` reads |
| `mmap_size` | 1024 MB | 256 MB |
| `cache_size` | 32 MB | 8 MB |

`main.war_attacks` is 57M rows across 7 indexes, so one 50-war batch does ~45k row inserts ×
7 index descents. The interior B-tree nodes those descents walk are ~40–50 MB (estimated from
`sqlite_stat1`) — served from the **mapping**, which is exactly why `cache_size` does *not* have
to cover them. `cache_size` only needs to hold a batch's dirty pages.

⚠️ `cache_size` does **not** inherit across `ATTACH` (it is per-pager), while an unqualified
`mmap_size` **does** become the default for later-attached databases. So `history` must be
pinned explicitly for both, or the 35 GB cold DB silently inherits `main`'s larger ceiling.
`db_manager.db_memory_pragmas(schema)` owns this; do not hand-write these pragmas.

### Operator-side settings that matter more than any pragma

Neither can be set from Python — `MALLOC_ARENA_MAX` must exist in the environment *before*
glibc initialises (so `.env` is too late; it belongs in the launch command), and `vm.swappiness`
is a kernel setting.

1. **`vm.swappiness` (biggest single lever).** The NAS OS's default (~60) lets the kernel swap
   anonymous memory to keep file pages cached. With swap on HDD that is precisely backwards.
   Lowering it to ~1–10 tells the kernel to drop DB page cache (re-read from SSD, ~100 µs)
   rather than swap the heap (~10 ms). **If this is set, the `mmap` ceilings above can safely go
   up again** — low swappiness is what actually removes the hazard.
2. **`MALLOC_ARENA_MAX=2`.** The 2026-09-07 `mallinfo2` reading was
   `arena=2280 MB, in_use=372 MB, free_not_returned=1908 MB` — **1.9 GB (~19% of the machine) of
   anonymous memory freed but never returned to the OS**, and anonymous means swap-eligible.
   glibc creates up to `8 × ncores` arenas that each fragment independently; with 261
   `to_thread`/executor sites on a 2-core box the process is at that ceiling. Capping arenas is
   a bigger, more certain win than any SQLite pragma here, and it costs one env var.

Verify both from the `/admin` Memory Profile: `[ALLOCATOR]` reports `arena`/`in_use`/
`free_not_returned` directly, so the fragmentation change is visible in one before/after.

---

## `gc.collect(1)` per cycle is a promotion pump, not a cleanup (2026-09-08, tracker #0106)

The 2026-09-04 policy — `gc.disable()` plus a per-cycle `gc.collect(1)` — caused a ~1 GB/hour
heap climb. It was reversed. The mechanism is worth internalising because the reasoning that
produced it was careful and still wrong.

**CPython promotes every surviving object to the next generation on each collection.** So a
collection is not only a reclaim, it is a *promotion event*. Firing `gc.collect(1)` at cycle
end — while that cycle's war population is still referenced by `temp_war_objects` /
`temp_war_stats` — promoted every survivor straight into generation 2. With automatic
collection disabled, nothing then drained generation 2 until the 03:00 UTC nightly sweep.

Measured on 3.14.7 (PROD's version): after surviving **one** `gc.collect(1)`, a cyclic object
is unreachable to every later `gc.collect(1)` — they free 0 and return in 0.0 ms — and only
`gc.collect(2)` frees it.

### The evidence trail

| Signal | Before | After the 2026-09-04 deploy |
|---|---|---|
| RSS climb (per continuous run) | ~1.4 MB/min | **~19 MB/min** (run starting 11 min after) |
| Nightly sweep reclaim | 211,262 | **11,457,899** (first night after) |
| Objects in gen-2 at day's end | ~200k | **10.1–11.5M** |

The arithmetic closes: ~480 cycles/day × ~20k survivors promoted per collect ≈ **9.6M/day**,
against the 10.1–11.5M the nightly sweep actually reclaimed.

### Why the existing test did not catch it

`test_gc_policy.py::test_repeated_cycles_do_not_accumulate` asserted exactly the right
property — "backlog accumulated across cycles despite per-cycle collects" — and stayed green
through the whole incident. The setup was the problem:

```python
for _ in range(6):
    _war_graph()              # result never bound -> garbage immediately
    freed.append(gc.collect(1))
```

Nothing is **live** at the collect, so nothing survives, so nothing is promoted. The failure
mode was unreproducible by construction. It now holds the graph across the collect, as the bot
does, and fails against the old policy (~14,880 objects stranded).

**Rule:** a GC test that never holds objects live across a collection cannot test promotion —
and promotion is where the bugs are.

### The policy that replaced it

The established pattern for latency-sensitive Python: **keep automatic collection enabled and
make it cheap**, rather than turning it off and hand-rolling a schedule.

```python
gc.collect(2)
gc.freeze()                                  # already done at startup
_, _, gen2 = gc.get_threshold()
gc.set_threshold(50_000, 30, gen2)           # CPython's defaults: 2000 since 3.12, and 10
```

1. **`gc.freeze()`** keeps the large static caches out of every scan — this is why PROD's
   live-set walk is only 0.9–4.2 s despite a multi-million-object heap.
2. **Raising `threshold0`** attacks promotion *at source*: objects are promoted only by
   surviving a collection, so collecting far less often in gen-0 means the vast majority die
   by refcounting before any collection sees them.
3. **Raising `threshold1`** (2026-09-09, build 40) cuts gen-2 frequency as well as gen-1,
   because CPython bumps `count[2]` once per gen-1 collection.
4. **Nightly full sweep** stays as a backstop; the RSS-triggered restart stays as a safety net.

Config: `CONFIG.gc_automatic` / `gc_threshold0` / `gc_threshold1` / `gc_per_cycle_collect`,
env-overridable as `GC_AUTOMATIC` / `GC_THRESHOLD0` / `GC_THRESHOLD1` /
`GC_PER_CYCLE_COLLECT`. `GC_AUTOMATIC=0` restores the withdrawn 2026-09-04 behaviour for
comparison.

### Why `threshold1` was raised 10 -> 30 (measured over 25 h on PROD, build 39)

981 logged pauses over one continuous 25 h 20 m run:

| | events | total pause | share of stall | objects reclaimed | efficiency |
|---|---|---|---|---|---|
| gen-1 | 875 | 760 s | 51% | 3,748,895 | 4,930 obj/s |
| gen-2 | 96 | 737 s | 49% | 30,901,837 | **41,931 obj/s** |

Total 1503 s of 90,360 s wall = **1.66%**. p95 loop lag 0.053 s.

**gen-1 spent half the stall budget to reclaim 12% of the objects** — gen-2 is 8.5x more
efficient per second of pause. Same mechanism as #0106's root cause: at gen-1 time the
cycle's war population is still *live*, so gen-1 walks it, finds it alive and promotes it,
reclaiming little; it dies at cycle end and gen-2 sweeps it in bulk.

The Discord-ACK damage was **entirely** gen-2: 95 of 96 gen-2 collections exceeded 3 s;
**zero** of 875 gen-1 collections did. So the target is gen-2 frequency, and `threshold1`
is the knob that gates it.

> **What is NOT yet measured:** each gen-1 now walks ~3x the accumulated content, so total
> gen-1 time will not fall 3x. The real saving is that objects get longer to die before
> anything walks them. Re-run this same census after a day on build 40 before tuning further.

Instruments that answer this, and the ones that do **not**:

| Question | Instrument |
|---|---|
| How often does each generation collect? | `[GC-STATS]` per-cycle deltas |
| What does a collection cost? | `[GC-AUTO]` (logs pauses >= 0.5 s) |
| What does the user feel? | `[LOOP-LAG]` p95 + `over_500ms`; each stall > 0.5 s is logged, at INFO below 2 s (routine gen-2 GC pauses), at WARNING from 2 s (Build 140) — so grep both levels when counting stalls |
| What is resident, and what is frozen? | Memory Profile `[GC OBJECT COUNTS]` |
| **Where does a GC pause come from?** | **NOT `PROFILE_PHASE1`** - see below |
| Is RSS growth live Python objects or the allocator? | `[MEM-GAUGES]` `py_blocks` vs `malloc_inuse/free` (tracker #0150) |
| **What is holding retained data?** | Memory Profile `[RETENTION]` referrer chains (tracker #0150) |

`PROFILE_PHASE1` cannot see a GC pause. cProfile instruments Python function *calls*, while a
collection runs inside the allocator, triggered by whichever allocation happened to cross the
threshold — so cProfile charges the 8-10 s to an essentially arbitrary victim function. It
does not merely miss the answer, it manufactures a wrong one. Use it for cycle wall-time
questions only, and read "The trap" section above first.

### PROD gen-2 cost model (measured, for tuning)

From the nightly two-pass timings (`total` vs a second back-to-back sweep = pure live-set walk):

`total ≈ 1.75 s fixed + live-set walk + 6.7 µs × N_garbage`

with the walk itself **0.9 s on a drained heap vs 3.4–4.2 s on a bloated one** — i.e. keeping
the heap small makes every subsequent collection cheaper. There is a **~2.7 s floor per full
collection** that no amount of extra frequency removes.

**Tuning instrument:** `[GC-STATS]` logs per-generation `collections/collected` deltas every
cycle. `[GC-AUTO]` only fires for collections ≥0.5 s, so it cannot answer "how often is CPython
collecting?" — which is the question `threshold0` tuning actually needs. Watch `[GC-STATS]`
`gen2=` alongside `[CYCLE-END] RSS=` and `[LOOP-LAG]`.

**Sources:** [Close — Taming the Python GC](https://making.close.com/posts/taming-the-python-gc/) ·
[CPython GC internals](https://github.com/python/cpython/blob/3.14/InternalDocs/garbage_collector.md) ·
[Python `gc` docs](https://docs.python.org/3/library/gc.html)

⚠️ **Version note:** the incremental collector landed in 3.14.0 and was
[rolled back in 3.14.5](https://pydevtools.com/blog/python-3145-rolls-back-the-incremental-garbage-collector/).
PROD and dev both run **3.14.7** (post-rollback, classic generational), confirmed from the
startup banner's `Python:` line — so dev GC *semantics* transfer. Timings still do not.

### `gc.freeze()` must only ever cover genuinely-permanent objects (2026-09-08)

Placement matters, and so does *not* running it a second time.

**Startup freeze — correct.** It runs after `CACHE.load_all()` and before the INIT-STEPs, so it
covers `clan_name_cache`, `temp_war_metadata` and discord.py's guild/member caches (populated
before `on_ready` fires, because discord.py chunks guild members first). Measured: **616,678**
objects against 465,610 clan entries + 42,704 temp-war-metadata entries. It cannot run twice —
`on_ready` returns early on both `on_ready_lock.locked()` and `fully_initialized`, which matters
because `on_ready` fires again on every reconnect.

**Nightly re-freeze — removed.** The nightly used to do
`unfreeze → collect → collect → freeze`. That re-`freeze()` covered **1,282,713–2,903,579**
objects — 2 to 4.7× the startup figure — because `gc.freeze()` captures *everything currently
tracked*, which at 03:00 means the in-flight war population, `coc_clan_cache` and the CWL
caches, not just the permanent baseline.

That is not harmless:

> **Frozen objects are exempt from cyclic collection.** Acyclic garbage still dies by
> refcounting, but coc.py's graphs are cyclic by construction — so a `coc.Clan` frozen at 03:00
> and TTL-evicted at 03:10 was garbage the collector could not see until the *next* night's
> `unfreeze()`, 24 hours later.

Under the disabled-collector policy this was dwarfed by the ~10M/day promotion leak. With
automatic collection restored it would have been the largest remaining surface the GC cannot
see. The nightly is now a plain full `gc.collect()` — no unfreeze, no re-freeze — which keeps
the startup freeze pure and leaves everything transient collectable.

What this gives up: post-startup permanent growth is no longer folded into the frozen set
(`clan_name_cache` gains ~400 entries/day). That is a trivial cost against a six-figure nightly
leak, and a restart re-establishes the freeze anyway.

**Rule:** freeze once, over a set you can argue is permanent. Never freeze on a schedule that
happens to catch live working data — "what is tracked right now" is not the same question as
"what is permanent".

---

## coc.py's own HTTP response cache is a memory structure — bound it (2026-10-03, tracker #0150)

`coc.Client` caches every decoded API response (~70-100 KB of Python objects for a clan or war)
until its Cache-Control max-age expires, capped by `cache_max_size` (default **10,000**). It is
invisible to `[CACHE STRUCTURE SIZES]`; a profile only shows it as live allocations at
`aiohttp/client_reqrep.py` (`loads(...)`). During the 2026-10-03 post-outage catch-up
(~10,600 responses per cycle) it held ~1 GB (1,059 MiB / 13.7 M allocations in one 18-minute
trace window).

Two bugs in coc.py 4.0.0's `FIFO` made it worse: a key deque that grows without bound while the
cache sits under its cap, and a swallowed `KeyError` on eviction once it is over. Both are fixed by
`_BoundedResponseCache` (`clashcontrol/coc_health.py`, installed by `apply_coc_library_patches()`),
and the cap is now `CONFIG.coc_http_cache_max_entries` (default 2000, env
`COC_HTTP_CACHE_MAX_ENTRIES`, 0 disables). ClashControl caches clans itself (`coc_clan_cache`), so
this cache only dedupes repeats inside a short window. `[MEM-GAUGES]` logs its size each cycle.

**Result (Build 133, 2026-10-03 .. 10-10):** the daily ~4 GB ramp that had forced an RSS restart
almost every day since 2026-09-29 did not occur once in a week. The longest run sat flat at
~2.6 GB (+1.5 MB/h over 62 h), through a CoC outage and CWL season. `[MEM-GAUGES]` also showed the
real reason this cache matters: it sits at its cap (2000/2000) with **8-23k pending expiry
timers**, so the API's `max-age` is on the order of an hour. Under the old 10,000 cap that working
set kept ~0.7-1 GB of decoded JSON permanently resident under constant churn. A replay of coc.py's
store path showed the old FIFO stays bounded at its cap (it does not grow without limit). The
remaining 1 GB -> ~4 GB RSS amplification (most likely pymalloc arena pinning from that churn) was
not measured. **Rule: treat any library-internal cache whose entries are decoded payloads as a
memory structure, and bound it by bytes-equivalent, not by the library's default entry count.**

## Finding the HOLDER of retained memory: `[MEM-GAUGES]` and `[RETENTION]` (tracker #0150)

Every profile up to 2026-10-03 could say where retained objects were *allocated* (tracemalloc,
`nframe=1`: the JSON decode line in aiohttp) and how many of each *type* exist — never what keeps
them alive. That is the question that decides a fix, and two investigations (#0009, #0106) spent
days on plausible-but-wrong holders. Since 2026-09-29 PROD has shown a ~4 GB ramp over a few hours
(not tied to a time of day: 06:15 one day, 09:15 another), which these two instruments exist to
pin down. (Outcome: the ramp stopped with Build 133's bounded coc.py response cache —
see the section above. Both instruments stay in place in case it returns.)

**`[MEM-GAUGES]`** — one line per cycle after `[PAGECACHE]` (`mem_diagnostics.format_mem_gauges()`):

| Field | Read it as |
|---|---|
| `py_blocks` | live interpreter memory blocks (`sys.getallocatedblocks()`). **Rises with RSS => retained Python objects.** Flat while RSS rises => allocator / fragmentation |
| `malloc_inuse/free` | glibc `mallinfo2()` in-use vs freed-but-not-returned, MB |
| `coc_http` | coc.py HTTP response cache entries / cap. A `(deque=N)` suffix means the bounded-cache shim is NOT in effect |
| `coc_clan`, `temp_war_*`, `notif_state`, `history_cache` | our own caches, entry counts |
| `tasks`, `timers` | live asyncio tasks and scheduled `call_later` handles (coc.py schedules one per cached response) |

Correlate each against `RSS=` over a ramp: whichever moves with it is the lead.

**`[RETENTION]`** — a section of the Memory Profile (`mem_diagnostics.build_retention_report()`),
written automatically by the RSS-triggered restart (i.e. *during* a ramp, which is exactly when
it is needed) and by `/admin Memory Profile`:

1. Counts gc-tracked dicts by **shape** (first keys, insertion order). One API endpoint always
   yields the same shape, so payloads are recognisable (`{state, teamSize, ...}` = a war,
   `{tag, name, type, ...}` = a clan).
2. Diffs against a census taken when the trace was armed (`QBcore.memtrace_shape_baseline`) and
   ranks shapes by **growth** over the traced cycle.
3. For the fastest-growing data shapes, walks `gc.get_referrers()` upward from sample objects until
   a **named** holder: `CACHE.<attr>`, `module X globals ['NAME']`, `coc.py HTTP response cache`,
   or an object attribute (`.slot` / `['key']`). One heap walk per level serves all chains, and
   the walk stops at a time budget (120 s on the RSS-restart path, which exits right after; 30 s
   for an interactive profile — the walk holds the GIL).

A chain ending in "no gc-tracked referrer" is held from C code or by an untracked owner (e.g. a
coc.py generator frame) — that ending is itself a finding.

**Frozen holders (Build 139).** `gc.get_referrers()` does not search the permanent generation
that startup's `gc.freeze()` creates, and the long-lived caches (`CACHE.temp_war_objects`,
`temp_war_stats`, module globals) are exactly the containers frozen there. The first PROD profile
(2026-10-10) therefore stopped every chain one step short of its holder. When no referrer is
visible, the walk now looks the object up **by identity** in the named roots (CACHE attributes
and their container sub-attributes, coc.py's cache, module globals) and marks that step "found
by identity". Do not unfreeze to make referrers visible — see the GC policy above.

**Census ordering fix (same change):** `save_memtrace_snapshot()` now takes the GC census *before*
`tracemalloc.take_snapshot()`. The snapshot holds one tuple per traced block (13.7 M on
2026-10-03); `gc.get_objects()` lists the youngest objects first, so a census after it hit the
5 M scan cap on those tuples alone (that profile reported 4,990,878 tuples and 317 dicts).


## Stall diagnostics: what blocks the event loop, and was it GC? (tracker #0163)

`[LOOP-LAG]` says THAT the loop stalled; these tools say WHAT was running. Evidence and design:
[plans/tracker-0163-event-loop-stalls.md](../../plans/tracker-0163-event-loop-stalls.md) (implemented from its sections 3-4; the fix candidates in section 5
wait for PROD data).

| Tool | Log tag | What it tells you |
|---|---|---|
| Stack sampler (daemon thread) | `[LOOP-STALL]` WARNING | The loop thread's stack (innermost frame LAST), running task + coroutine, update-cycle phase, once the loop has been silent for `LOOP_STALL_STACK_AFTER_S` (2.0 s). A second sample only at 3x that. At most `LOOP_STALL_STACK_MAX_PER_HOUR` (20) per hour. `LOOP_STALL_STACKS=0` disables. |
| GC classification | suffix of `[LOOP-LAG] Event loop stalled ...` | `gc=N.NNs (gen-N) -> GC` when >=70 % of the stall was inside collections, else `-> NON-GC`. GC-dominated stalls get a one-line INFO `[LOOP-STALL] ... no stack sampled` instead of a stack: the collector holds the GIL, so the sampler thread only wakes AFTER it and a stack would be meaningless. |
| 300 s summary | `[LOOP-LAG] Last 300s: ... gc_stalls=N non_gc_stalls=M` | Trend of the two kinds. |
| Heap census | `[HEAP-CENSUS]` (nightly, after `[GC-ATTRIBUTION]`) | Top-20 live object types and delta vs the previous night: which structure grows with uptime (and therefore lengthens the full GC pass). `HEAP_CENSUS_NIGHTLY=0` disables. |
| Gauges | `[MEM-GAUGES]` | `clan_history=<clans>/<rows>`, `history_cache=<entries>/<rows>`, and sizes of the lazily-filled never-evicted caches `league_war_cache`, `league_group_cache`, `player_cache`, `clan_name_cache`, `clan_dt_cache`. |

### Reading a `[LOOP-STALL]`

* The LAST line of the stack is the code that was executing; the lines above are its callers. A sync
  function under `async` code (a DB call, a file read, `json` of a big payload) is the typical culprit.
* `task=... coro=...` names what the loop was stepping; `phase=` is `QBcore.current_cycle_phase`, set at the
  update-cycle phase boundaries (`phase3-file-processing`, `raid-update`, `sleep`, `nightly-maintenance`, ...).
  `idle` / `sleep` with a user-command coroutine points at a command handler, not the cycle.
* `task=unknown` means the cross-thread task lookup failed; the stack is still valid.
* A stack sample is a snapshot at ~2 s, not the start of the stall; a long stall with two samples showing the
  same frame is the strongest evidence.
* **A stack shows where the loop IS, not what used the time.** Many ready callbacks run in ONE loop
  iteration; the sample lands in whichever runs at that moment. #0163's first NON-GC stack pointed at role
  sync, but the time went into the step scheduled just before it (a per-member linear scan of the ~8k-row
  UNASSIGNED pool, fixed in Build 218). Before fixing a sampled function, check that its own cost can add up
  to the stall: read the code path and time it on real data.
* Pattern to avoid on the loop: a lookup inside a per-item loop that scans a list growing with the data
  (`next(p for p in big_list if p[k] == x)` per member). Build a dict index once per call instead.

### Evaluating after a PROD run (2-3 days)

```
grep -c "NON-GC" logs/*.log                      # stalls GC does not explain
grep -A25 "\[LOOP-STALL\] loop blocked" logs/*.log   # the stacks
grep "HEAP-CENSUS" logs/*.log                    # nightly growth by type
```

`daily_log_summary` already groups GC and NON-GC stall lines separately (it normalises numbers). If NON-GC
stacks name one function, that function is the fix target; if nearly everything is GC, the lever is the live
object count (see `[HEAP-CENSUS]` / the `[MEM-GAUGES]` row counts), not code.

Design constraints worth keeping: the sampler reads `sys._current_frames()` from another thread (read-only,
cheap), never logs locals or argument values (user data), never raises, and costs one `Event.wait(0.25)` wakeup.

## Per-phase cycle timing: `[CYCLE-PHASES]` (tracker #0164)

Every cycle logs one line after `[CYCLE-SUMMARY]`:
`[CYCLE-PHASES] wall/cpu s: cycle-start=5.5/5.4 phase1-fetch=35.2/31.0 … | total=…`. The
phases are the `QBcore.set_cycle_phase()` calls in `ClashControl.py` (the same labels the
`[LOOP-STALL]` sampler reports), in the order first entered; a phase entered twice is summed.
CPU is `time.process_time()`, i.e. all threads, like `[PHASE-1-CPU]`. `cycle-start` includes
the clan categorization; `cycle-tail` ends before `cwl-ended-sweep`; `role-sync` includes the
CWL DM re-route; `leaderboards` and `reposts` are only present when Discord is available.
Always set a cycle phase through `set_cycle_phase()`, never by assigning
`QBcore.current_cycle_phase` (that skips the timer). Nightly maintenance is the exception: it
can run outside a cycle and saves/restores the label directly.

## Costs that grow with uptime: per-cycle work over the war caches (tracker #0164)

Phase 1 fetches far more clans than are tracked, and every fetched in-war clan enters
`CACHE.in_war_clan_tags` / `temp_war_stats`. The startup loader only fills the rows for tracked
clans (`has_active_subscriptions`) and for clans of players with war reminders on or watched as
buddies (`_clans_of_reminder_players()`), so a restart hides any per-cycle cost that walks them: on
PROD (Build 228, 2026-12-15) the war-notification pass grew from 0.2 s after a restart to
14-17 s CPU per cycle after a day (`active_wars` 242 -> 27,600), and `temp_war_objects` from 289
to 32,468 payloads, which tripled the live heap and lengthened the gen-2 GC pauses to 7-9 s.

Since Build 230: `_get_active_wars()` skips wars that cannot notify anyone (`_war_may_notify()`:
untracked clan and no member with reminders on or watched), and `save_war_object()` caches the
payload only for tracked clans (`CacheManager.is_tracked_clan()`); everyone else's readers use
the temp file. Rule for new code: anything that walks a war cache every cycle must say which
clans it needs, and a performance check must compare a cycle after a day of uptime, never only
the first hour after a restart.

## Current-war rows are packed tuples: GC cost by object type (tracker #0167)

`CACHE.temp_war_stats` holds one row per player of every running war of every polled clan. It
fills within about a day of uptime and levels off at ~28,000 clans, ~700,000 rows. As dicts those
were 90 % of the live objects (`[HEAP-CENSUS]`) and drove the 2.1-2.5 s gen-2 pauses.

`clashcontrol/war_rows.py` stores each clan as nested plain tuples of strings and numbers.
CPython stops tracking such tuples once a collection has seen them, so they cost later
collections nothing. DEV measurement, 28,000 clans x 25 players, Python 3.14: 728,001 tracked
objects, 80 ms per full collection and 473 MB as dicts; 37 objects, below 1 ms and 236 MB packed.
On PROD gen-2 pauses fell from 2.02 s to 1.02 s on average, live objects from ~800,000 to 143,652.

Rows of untracked clans must stay available: a member with war reminders on can play in a clan
no guild tracks, and "tracked clans only" would silently drop that member's DMs.

Rules: read through `CACHE.get_temp_war_stats()` (a copy) or `get_temp_war_player_tags()` (no
rows rebuilt; use it for anything that walks all clans), write through `set_temp_war_stats()`.
A large cache of flat records belongs in plain tuples, not in dicts, lists or dataclasses.

## Leaderboard pass: render only what changed (tracker #0164, Build 232)

The leaderboard pass reposts the same content every cycle, so its cost is mostly recomputing
unchanged results. Three memos, each keyed on everything the result depends on:

- **Name width** (`clashcontrol/formatting.py`): `_discord_char_width()` caches per character and
  `best_practice_player_cell()` per `(name, width)`; the layout measures every prefix of every
  name, ~285k character lookups per cycle before.
- **Win probability** (`QBwarsim.monte_carlo_war_prediction()`): returns the stored result while
  `_mc_input_key()` (tags, stars, members' town halls and attacks, leagues, skill factors) is
  unchanged. Side effect, intended: the unseeded simulation no longer moves the posted win %
  between cycles. A change to the probability model must call `clear_monte_carlo_memo()` (a restart
  also clears it).
- **CWL group image** (`render_cwl_group_image_cached()`): last PNG per highlighted clan in
  `CACHE.cwl_group_image_cache`, re-rendered when season or standings change.

QBwarsim's process pool is not involved: it starts only at `n_sim >= workers * 2000`, and the bot
runs 1,000 simulations per war, because starting spawn workers costs more than the work.
