# Rate Limiting Implementation

## Overview
Implemented BatchThrottler-based rate limiting with parallel API calls to maximize war update throughput while respecting CoC API limits.

## Architecture

### 1. BatchThrottler Rate Limiter
- **Library**: Uses coc.py's `BatchThrottler` for true parallelization
- **Configuration**: `key_count=10, throttler=coc.BatchThrottler, throttle_limit=100`
- **Keys**: 10 API keys auto-managed by coc.py
- **Configured Limit**: `throttle_limit=100` total requests/sec across all keys (i.e., 10 keys × 10 req/sec per key)
- **Benefit**: Requests across keys execute in parallel, not sequentially

### 1a. Startup key sanity check
`coc.py`'s own key rotation (`HTTPClient.initialise_keys()`, run during `login()`) only checks a
candidate key's name + registered IP against the developer-portal listing before reusing it across
restarts — it never test-calls the key itself. A key that's been revoked or is otherwise broken on
Supercell's auth side, while still listing normally on the portal, therefore stays silently in rotation
forever: every restart picks it back up, and since `BatchThrottler` cycles through the key list in a
stable order, the same fraction of requests keeps failing with `Invalid authorization` on every run. See
[clashcontrol/docs/COPILOT_PITFALLS_COOKBOOK.md](COPILOT_PITFALLS_COOKBOOK.md) Pitfall 24 for the incident (2026-08-09) this guards against —
it went undetected for over an hour across 5 DEV restarts because nothing checked at startup, only
surfacing later as scattered per-war 403s.

`ClashControl.py: _validate_coc_api_keys()` runs as a fire-and-forget background task right after
`coc_client.login()` (reference held on `QBcore.coc_key_sanity_task` so it isn't garbage-collected
mid-flight; runs from `on_ready()` so the Discord client is already connected by the time it fires).
It tests each of the `key_count` keys directly (bypassing the round-robin) against the cheap, tag-free
`/locations` endpoint, and on any failure logs a `[COC-KEY-SANITY]` `CRITICAL` line naming the
1-indexed position(s) — **and DMs the configured `SERVER_ADMIN`** via `CACHE.send_user_dm()`, on both
DEV and PROD, since a log-only alert had already gone unnoticed for over an hour across 5 restarts in
the incident this guards against. If `SERVER_ADMIN` isn't configured, or the DM can't be delivered
(DMs disabled, bot blocked), it logs a `WARNING` noting that instead — the `CRITICAL` log line is
always written either way. One `INFO` line if all keys pass. It does not block startup and does not
raise; a broken key must still be fixed manually (delete the affected account's `"Created with coc.py
Client"` keys at developer.clashofclans.com and let `coc.py` recreate a fresh set
on the next login) — this only makes the failure visible immediately instead of days later.

### 2. Centralized API Access

All CoC API calls route through `CACHE` (cache_manager):

```python
# Clan data (with stale-while-revalidate caching)
clan_obj = await CACHE.coc_clan_cache.get_clan(clan_tag)

# War data (no caching - always fresh)
war_obj = await CACHE.get_current_war_from_api(clan_tag)
```

**CoCClanCache Strategy** (stale-while-revalidate):
- **Fresh** (< 280s soft TTL): Return cached data immediately
- **Stale** (280s–600s): Return cached data + fire-and-forget background refresh
- **Expired** (> 600s hard TTL): Blocking API fetch

**Benefits:**
- Dramatically reduces blocking API calls during normal operation
- Background refreshes keep cache warm without user-facing latency
- Single point of control for rate limiting
- Easy to add logging/monitoring

### 3. Parallel Processing

Main loop uses a multi-phase pipeline (parallel API I/O, then deterministic file/DB
processing). The actual phases emitted by `ClashControl.py` are tagged `[PHASE-1]`,
`[PHASE-1.5]`, `[PHASE-2]`, `[PHASE-3]` and `[PHASE-3B]`:

```python
# PHASE 1: parallel CoC API fetches for active clans (async)
fetch_tasks = [fetch_single_clan(clan_tag, is_active) for clan_tag, is_active in clans_to_update]
fetch_results = await asyncio.gather(*fetch_tasks, return_exceptions=True)

# PHASE 1.5: CWL war-tag recovery batch (async) — re-fetches active CWL wars whose
#            war tags were discovered during Phase 1, writing their temp JSON.

# PHASE 2: orphaned CWL recovery (async) + background WAL checkpoint dispatch
failed_clans = {clan_tag for (clan_tag, _, war_data) in fetch_results if war_data is None}
await process_orphaned_cwl_wars(failed_clans)

# PHASE 3: sequential processing of active-clan fetch results (sync)
for clan_tag, is_active, war_data in fetch_results:
   if war_data is None:
      manage_war_files(clan_tag, "")  # finalize any orphaned/updated wars
      continue
   process_clan_war_data(clan_tag, war_data)

# PHASE 3B: finalize temp files for passive (inactive) clans (sync), using an
#           mtime-based skip-until optimization so unchanged passive war files on
#           HDD/server-machine are not re-read every cycle.
```

**Notes:**
- Phase 1 is the primary beneficiary of `BatchThrottler` (many concurrent API requests).
- Phase 1.5 batches CWL war-tag follow-up fetches discovered during Phase 1.
- Phase 3 and Phase 3B remain intentionally sequential to avoid race conditions in
  file/DB work. Phase 3B additionally skips unchanged passive war files via an
  mtime / skip-until cache to minimize server-machine I/O.


## Implementation Details

### Modified Files

1. **cache_manager.py**
   - Added `coc_client` attribute to CacheManager
   - Added `get_current_war_from_api()` wrapper method
   - Updated docstring with rate limiting info

2. **ClashControl.py**
   - Modified `startup_login()` to create client with `key_count=10, throttler=coc.BatchThrottler, throttle_limit=100`
   - Stores client in both `QBcore.coc_client` (backward compat) and `CACHE.coc_client`
   - Refactored `main()` to use `asyncio.gather()` for parallel updates
   - Improved logging with success/failed counts

3. **QBhelperfunctions.py**
   - Replaced `QBcore.coc_client.get_current_war()` with `CACHE.get_current_war_from_api()`

### Key Design Decisions

**Q: Why not cache war data like clan data?**
A: War data is always single-use and needs fresh data for real-time statistics. Caching would provide no benefit.

**Q: Why use coc.py's BatchThrottler instead of custom?**
A: It manages multiple API keys automatically, uses true parallelization (not sequential queuing), and integrates seamlessly with coc.Client.

**Q: How does BatchThrottler differ from the default throttler?**
A: The default throttler processes requests sequentially per key. BatchThrottler dispatches requests across keys in parallel, allowing higher concurrency up to the configured `throttle_limit` (bounded by the per-key limit).

**Q: `CACHE.get_player()` lives in `cache_manager.py` — is it cached?**
A: **Yes, but only briefly** (since 2026-08-22; before that it was completely uncached and every
call was a live API round-trip). It is a read-through cache keyed on the *normalized* tag with a
`_PLAYER_CACHE_TTL` of 60s and a hard `_PLAYER_CACHE_MAX_ENTRIES` cap of 1000, enforced on insert
and swept once per update cycle via `evict_stale_player_cache()`. It exists to collapse bursts and
repeated commands — it is **not** a source of durable state. Consequences for any code that calls
it:

- **Pass `force_fresh=True` when the value becomes persisted state or freshness *is* the feature.**
  Currently: the registration/link paths (`_link_player_to_user`, `process_player_registration`,
  the UNASSIGNED-restore refresh, `ManualPlayerTagModal`) and the "My Accounts" refresh button.
  A link records `player_name`/`th_level`/`current_clan_tag`/`coc_role` and the role sync runs off
  that same data immediately afterwards, so a cached read could persist a clan the player already
  left and assign the wrong in-game role. `tests/integration/test_account_protection.py` asserts
  the linking path never reads from the cache. Verification itself is unaffected either way —
  `verify_api_token()` calls the CoC API directly and never goes through `get_player()`.
- **Never loop over `get_player()` serially.** The cache does not help a single command over many
  *distinct* tags — each is still one round-trip, and those calls are slow (2–5s each is normal)
  whenever the background clan-poll cycle is saturating the API. `/whois` did exactly this and took
  30s for a user with 82 linked accounts (2026-08-22) before being changed to a bounded-parallel
  `asyncio.gather`.
- **Bound the parallelism.** Use an `asyncio.Semaphore` (10 is the convention here — see
  `_whois_logic` in `QBdiscordcmds.py` and `_cleanup_sem` in
  `QBdiscocmdshelper_admin_command.py`) rather than a bare `gather` over an unbounded list: the
  rate limiter is shared with the poll cycle, so a large fan-out starves it.
- **Prefer the account cache when it is good enough.** `CACHE.user_accounts[uid]["players"]`
  already carries `player_name`, `th_level`, `current_clan_tag` and `coc_role`, kept fresh for
  every tracked account by the clan-poll cycle (`coc_cache.py`'s
  `update_player_info_in_user_accounts`). Only hero levels and live league data actually require a
  `get_player()` call.
- **Timeouts belong on the batch, not each call.** A per-call `wait_for` budget that is fine when
  the API is idle will fire repeatedly under cycle load; one budget for the whole gather, with a
  cached-data fallback, degrades far more gracefully.
- **Failures are never cached**, so an immediate retry after a transient API error can still
  succeed. There is also deliberately **no stampede lock**: two concurrent misses for the same tag
  both hit the API, which costs one redundant idempotent GET — cheaper than a per-tag lock dict
  that would itself need bounding.

## Discord role-edit concurrency

Everything above bounds *outbound CoC API* calls. `clashcontrol/guild_role_manager.py` has a separate,
smaller bound for *Discord* role-edit calls, added 2026-08-23 after `log_time_gaps.py` found 4
gaps of 34s/17.9s/17.8s/11.1s inside one ~5min PROD update cycle, all attributable to
`sync_roles_for_clan_members()` awaiting `sync_roles_for_user()` one Discord user at a time in a
plain serial loop.

- **`_ROLE_SYNC_CONCURRENCY = 5`** (module constant in `guild_role_manager.py`), used by both
  `sync_roles_for_clan_members()` and `sync_all_roles_for_guild()`: each call builds its own
  `asyncio.Semaphore(_ROLE_SYNC_CONCURRENCY)` and fans out `sync_roles_for_user()` calls through
  it via `asyncio.gather(..., return_exceptions=True)` — the same shape as Phase 1's fetch
  semaphore above, just a separate instance per call rather than a shared module-level one.
- **Why per-call, not shared module-level**: Discord's role-edit rate limit is per-guild.
  Sharing one semaphore across all guilds/clans would couple unrelated guilds' syncs for no
  benefit.
- **Why 5, not Phase 1's 20**: Phase 1's ceiling is outbound connection/SSL pressure against the
  CoC API. Here, discord.py already serializes the actual role-edit HTTP calls behind its own
  per-guild rate-limit bucket lock — so concurrency above a handful mostly just queues up behind
  that lock. The actual win is overlapping the *non-bucket* work: `fetch_member()` round-trips on
  a local-cache miss, and the large fraction of calls that are pure no-ops (`assign_role_to_member`
  / `remove_role_from_member` return immediately when the role is already in the desired state,
  no Discord call at all). 5 was a starting value, not a measured optimum — revisit if PROD logs
  still show a meaningful gap after this landed.
- **Exceptions are correlated back to the user/member after `gather()`**, not swallowed inside
  the per-user worker — `sync_all_roles_for_guild()`'s `synced`/`errors` tally depends on being
  able to tell "confirmed not a guild member" (`sync_roles_for_user()` returning `False`) apart
  from "the call itself blew up" (an `Exception` in the gathered results).

## Future Enhancements

### Monitoring & Metrics

Add logging for:
- Requests per second (actual vs limit)
- Cache hit/miss/stale ratios
- Background refresh success rate
- API errors and rate limit hits
- Average request latency by type

## Testing

**Test scenarios:**
1. ✅ Single clan update (baseline)
2. ✅ 10 clans in parallel (at rate limit)
3. ✅ 50 clans in parallel (exceeds rate limit - should queue)
4. ✅ Error isolation (one clan failure doesn't stop others)
5. ✅ Rate limit safety (no 429 errors from CoC API)

## Performance Impact

**After:** Parallel API fetches with BatchThrottler (10 keys) + sequential processing
- Total cycle time depends on API latency, number of clans, and local file/DB work.
- The configured request budget is higher, so API fetches are less likely to become the bottleneck.

## Configuration

Current settings:
```python
# In startup_login()
client = coc.Client(
    key_count=10,                     # 10 API keys managed automatically
    throttler=coc.BatchThrottler,     # Parallel request dispatching
    throttle_limit=100                # 100 req/sec total (10 keys × 10 req/sec)
)
```

To adjust:
```python
# Conservative (fewer keys, lower throughput)
client = coc.Client(key_count=5, throttler=coc.BatchThrottler, throttle_limit=50)

# Single key (fallback, sequential)
client = coc.Client(throttle_limit=10)
```

**Recommendation:** Keep `key_count` and `throttle_limit` aligned with the official per-key limit (10 req/sec/key). Reduce `key_count` only if encountering key provisioning/account limits.

## coc.py payload-shape breakage (`apply_coc_library_patches`)

The vendored `coc.py` parses API payloads eagerly inside object construction, so a payload
shape the library did not anticipate fails the **whole** fetch, not just the field involved.
Two mechanisms exist for that, and they solve different halves of the problem.

### 1. Compatibility shims — `apply_coc_library_patches()` (`clashcontrol/coc_health.py`)

Called from `startup_login()` before the client is created; idempotent, because
`startup_login()` is also registered as `coc_retry()`'s reconnect callback.

Current shim: `coc.Clan._from_data` tolerating `clanCapital` without `districts`.
`coc.py` 4.0.0 guards on `clanCapital` being truthy and then indexes `["districts"]`
unconditionally. From 2026-08-31 the CoC API began returning a non-empty `clanCapital`
with no `districts` key, raising `KeyError: 'districts'` during `Clan` construction (a
generator expression evaluates its outermost iterable eagerly). The shim normalises the
payload to `districts: []` before the original parser runs, landing on the same empty list
the library's own `else` branch produces. Clan Capital data is not persisted by ClashControl, so
this is lossless here.

Observed cost before the shim (2026-09-01 PROD): 438 distinct clans, 42,871 failed
`get_clan()` calls in one day, ~65 s added to every PHASE-1 (median PHASE-1 31.8 s -> 90.4 s),
and no war tracking at all for those 438 clans while it lasted.

Running total is exposed as `get_coc_stats()["capital_districts_fixups"]`; the shim itself
logs only the first occurrence, since it fires once per affected clan per cycle.

### 2. Parse-error fast-fail — `coc_retry()`

`ValueError` and `KeyError` from the library are **never retried** — they mean the response
could not be parsed (unknown enum value, or a key the library indexes unconditionally that
the API stopped sending), and a retry produces the identical error. Without this, each
affected clan costs 3 HTTP requests plus 1s+2s of backoff in one of only 20 concurrency
slots. This is the generic guard; a shim above is the actual fix for any specific key.

**When the CoC API changes shape again**: expect the symptom as a flood of one repeated
`[COC-API-ERROR] ... failed after 1 attempt (parse error, no retry)` signature plus
`failed=N (WarDataFetchError=N)` in `[CYCLE-SUMMARY]`. Add a shim to
`apply_coc_library_patches()` rather than patching `venv/`, which is not version-controlled
and is lost on every reinstall.

## CoC API Maintenance Handling

CoC server maintenance is a **global outage** lasting 10–30+ minutes. Retrying individual
clan fetches within the same cycle is pointless and caused extreme cycle bloat:

> 1889 clans × (10s sleep + retry + 20s sleep) / 20 concurrent slots ≈ **2833s extra**
> — observed in the wild as a 3204s cycle on 2026-05-26

### Strategy: cycle-wide fast-fail (`clashcontrol/coc_health.py`)

- `_maintenance_detected` (bool) — module-level flag, reset at each cycle start
- **First** `coc.Maintenance` received by any concurrent `coc_retry()` call:
  - Sets `_maintenance_detected = True`
  - Logs **one** `[WARNING] [COC-MAINTENANCE]` with the clan that triggered it
  - Raises immediately — no sleep, no retry
- **All subsequent** concurrent `coc.Maintenance` hits (flag already set):
  - Log at `DEBUG` only
  - Raise immediately — no sleep, no retry
- After `asyncio.gather()` completes Phase 1, `ClashControl.main()` checks `is_maintenance_detected()`
  and emits one `[PHASE-1] [WARNING]` summary with the total affected clan count
- Phases 2–4 still run normally on existing temp files — war finalization is unaffected
- **Next cycle** (≥5 min later): `clear_maintenance_detection()` resets the flag;
  all API calls re-probe the CoC API as normal

### Result

| Scenario | Before | After |
|---|---|---|
| Maintenance log noise | ~3800 WARNING lines / event | 1 WARNING + N DEBUG lines |
| Cycle duration during maintenance | ~53 min (2026-05-26) | ~5 min (fast-fail) |
| Phases 2–4 | Blocked waiting for retries | Run normally on existing temp files |

## CoC API Gateway-Outage Circuit Breaker (tracker #0150)

`coc.GatewayError` is raised by coc.py only **after its own 5 internal attempts** — for a timeout
that is 5 × the 30 s client timeout plus 1+3+5+7 s of backoff, **~170 s per call**. Unlike a
maintenance 503 (fast), a gateway outage is *slow*, so a flag alone is not enough. (A DNS failure
was once listed here as "instant" — it is not; see the DNS-outage breaker below.)

> 2026-10-03: the CoC API timed out from 02:03 to 07:01. Without a breaker each clan cost
> ~9 min (3 wrapper attempts × ~170 s), 50 at a time — one cycle ran **11,376 s** and logged
> 2,807 WARNING + 2,521 ERROR lines.

### Strategy (`clashcontrol/coc_health.py`)

- `coc.GatewayError` gets **at most one** wrapper retry (it already had 5), and none once tripped.
- Every GatewayError is timestamped; **≥ 25 within 120 s** trips `_gateway_outage_detected` and
  logs one `[WARNING] [COC-GATEWAY-OUTAGE]`. Threshold measured on PROD: the 2026-10-01
  flakiness peaked at 11/60 s and always recovered on one retry; the 2026-10-03 outage hit
  50/60 s (the whole Phase-1 concurrency failing together).
- Once tripped, `coc_retry()` **refuses every call before it reaches the network** (pre-check at
  the top of the retry loop, also before an in-flight retry) and raises `coc.GatewayError`.
- Phase 1 logs per-clan gateway failures at DEBUG once tripped (WARNING before), buckets them as
  `api_fail:Gateway`, and emits one `[PHASE-1]` summary WARNING. A failed fetch never stamps
  `last_war_update`, so those clans are simply retried next cycle.
- `clear_gateway_outage_detection()` runs at each cycle start, so every cycle re-probes. During a
  long outage each cycle therefore costs ~one timeout (~170 s) instead of hours.
- **Fan-outs after Phase 1 must check the breaker too** (Build 134). Phase 2
  `process_orphaned_cwl_wars()` and the raid update return before their per-war / per-clan
  `gather()` when `is_gateway_outage_detected()`. On 2026-10-04 they fast-failed one call and
  logged one warning each (64,055 + 1,562 in three hours). An outage also *inflates* the orphan
  list: every Phase-1 failure is a "failed clan", and the failed-clans rule treats its newest CWL
  file as an orphan. Any new per-clan API step that runs after Phase 1 should do the same.
- Verified on PROD 2026-10-04 02:06-05:02: 36 tripped cycles of 190-209 s each, vs one
  11,376 s cycle on 2026-10-03.

## CoC API DNS-Outage Circuit Breaker (Build 193)

A DNS failure (`aiohttp.ClientConnectorDNSError`, "Temporary failure in name resolution") is
never retried, but it is **not fast**: on the server-machine each lookup waited ~25 s for the
resolver. The original breaker only set a flag and stopped retries, so every clan still made its
own doomed lookup.

> 2026-10-16: the NAS lost DNS 10:41–11:12 and 18:55–18:58. Phase 1 of the 10:41 cycle took
> 321 s for 604 clans (all failed), the cycle 1,564 s, and the day logged 1,654 per-clan
> `[PHASE-1]` ERRORs plus 56 `[RAID-UPDATE]` warnings.

Same shape as the gateway breaker: **≥ 10 DNS failures within 60 s** trip
`_dns_failure_detected` (one `[WARNING] [COC-DNS-OUTAGE]`); `coc_retry()` then refuses calls up
front with `CocDnsOutageError` (a `aiohttp.ClientConnectionError`); Phase 1 logs per-clan DNS
failures at DEBUG once tripped (WARNING before), buckets them as `api_fail:DNS` and writes one
`[PHASE-1]` summary WARNING; the raid update and `process_orphaned_cwl_wars()` skip their fan-out
when either breaker is tripped. A real outage fails the whole Phase-1 concurrency within a second;
an isolated resolver hiccup (2 lines on 2026-10-07) stays far below the threshold. Cleared at each
cycle start by `clear_dns_detection()`.

Not covered: Discord-side DNS failures in the same window (leaderboard posts retried 4× with 15 s
waits) kept the 10:41 cycle running another ~20 min after Phase 1. Discord was unreachable then
anyway, so this only delays the next cycle.
