# Database Architecture — History

Dated decisions, incidents and superseded designs, moved out of `DATABASE_ARCHITECTURE.md`
(2026-12-13) so that file describes only the current system. Entries are kept as written at
the time; where one says SUPERSEDED, a later entry replaced it. Current behaviour:
`../DATABASE_ARCHITECTURE.md`.

## Migration and maintenance history

### Phase 1: Infrastructure (Complete ✅)
- Created database schema
- Implemented WAL mode + pragmas
- Built db_manager.py module
- Established connection patterns

### Phase 2: War History (Complete ✅ → Retired in Phase 9)
- Migrated 47,220 war records from CSV to `war_history` table
- Production deployment: 2026-02-14
- **Retired**: Table dropped in Phase 9; all data migrated to `war_attacks`

### Phase 3: Maindata (Complete ✅)
- Migrated 7 JSON files to 13 tables
- Implemented foreign key relationships
- Removed all feature flags
- Exclusive database mode: 2026-02-15

### Phase 9: war_history Retirement (Complete ✅)
- Migrated 5,060 legacy-only rows from `war_history` → `war_attacks` (synthetic: attack_order=1, destruction=0.0)
- Stopped dual-write in QBcsvhandling.py
- Removed hybrid fallback query from `get_clan_attack_history_sync()`
- Deleted 13 legacy methods from db_manager.py (~638 lines)
- Dropped `war_history` table from schema
- Updated admin integrity command, scripts, and 12+ test files
- All 1307 tests passing

### 2026-05-09: CWL Round Tracking (Complete ✅)
- New tables: `cwl_league_groups` (1 row/clan/season; maps clan to its 8-clan group) and
  `cwl_league_rounds` (1 row/war; maps war_tag → round 1-7 + league_group_id)
- New column: `war_summary.round_number INTEGER` (NULL = regular war or pre-feature CWL)
- New index: `idx_cwl_league_groups_id ON cwl_league_groups(league_group_id, cwl_season)`
- New db_manager methods: `upsert_cwl_league_data()`, `get_cwl_round_for_war_tag_sync()`
  (`backfill_cwl_round_numbers()` was also added here but **removed 2026-05-15** — see below)
- Processing logic: `CacheManager._process_league_group_response()` + `_make_league_group_id()` —
  called automatically from `get_league_group()` on every fresh API response; also triggered
  by Layer 2 fallback in `fetch_war_data_from_api()` at finalization time when round unknown
- All changes idempotent: `CREATE TABLE IF NOT EXISTS`, `ALTER TABLE` guarded, `INSERT OR IGNORE`
- 1317 tests passing

### 2026-05-10: CWL Group Standings (Complete ✅)
- 5 new columns on `cwl_league_groups` via idempotent `ALTER TABLE` in `_setup_tables()`:
  `league_rank TEXT`, `cwl_ended INTEGER DEFAULT 0`, `group_rank INTEGER`,
  `total_stars INTEGER`, `total_destruction REAL`
- `league_rank`: populated by `CacheManager._process_league_group_response()` on every
  fresh `get_league_group()` API call (reads `warLeague.name` from raw response).
- `total_stars`: SUM(clan_stars) + SUM(CASE WHEN result='win' THEN 10 ELSE 0 END) —
  includes the 10-star win bonus per war to match in-game display.
- `total_destruction`: SUM(clan_destruction * team_size) — sum of all individual attack
  destructions (avg% × team_size per war) to match in-game display.
- New db_manager methods: `get_cwl_group_info()`, `get_cwl_group_war_stats()`,
  `update_cwl_group_stats_batch()`, `update_cwl_league_rank()`
- Migration script (one-time use, deleted after completion): `migrate_cwl_league_groups_v2.py` — backfilled
  `league_rank` for past seasons using majority-vote from `clans.war_league`.
  Tie fallback: median-by-tier heuristic (picks middle league when votes are tied).
  Tested on 2026-04 (1715 groups updated, 10 ties resolved by heuristic) and 2026-05.
- **2026-07-26 fix**: `_process_league_group_response`'s `clan_name_cache` fallback (used
  because `get_league_group()` doesn't return `warLeague` per clan) must gate on the league
  group's **live API `.state`** (`"preparation"` / `"inWar"` = safe, anything else = season
  already ended), not on the DB's own `cwl_ended` column. `cwl_ended` only flips once
  `update_cwl_group_stats_batch` observes every clan's expected war count in `war_summary`,
  which can lag well behind the real-world season end — and a clan's league in
  `clan_name_cache` reflects promotions/demotions almost immediately after the season ends.
  A group processed again in that lag window silently overwrote (or first-populated)
  `league_rank` with the clan's *next*-season league. Symptom: `/leaderboard cwlgroup` run
  after CWL ended showed the clan's post-promotion league instead of the one it actually
  competed in.
  **Same-day follow-up**: a second, related incident (confirmed against the in-game war log)
  showed the actual flaw is broader than just `cwl_ended` lag. Both the `raw_data` lookup and
  the `clan_name_cache` fallback pick a single "representative" clan's *current* league and
  apply it to the whole group. That's only valid while the season is active — group members
  share one league only by construction (grouping happens at that shared league). Once the
  real season ends, promotions/demotions apply almost immediately and members diverge to
  *different* current leagues (some up, some down, some unchanged), so any one of them can be
  wrong. Confirmed case: a group's `league_rank` was written as "Crystal League I" — the
  post-CWL league of two *demoted* bottom-of-group clans — while the group (and every other
  member, including the clan the standings were rendered for) had actually played that season
  in "Master League III". Fix: gate **both** sources (not just the cache fallback) on the
  league group's live `.state`; the `raw_data` path previously ran unconditionally regardless
  of season state.
  **Bulk repair + permanent self-heal**: the write-time fixes above don't repair rows already
  corrupted before they landed, and a frozen (`cwl_ended=1`) row's `league_rank` was never
  re-examined afterwards. Two additions close that: (1) `clashcontrol/scripts/audit_cwl_league_rank.py
  reconstruct` — a one-time, mostly-zero-API-call bulk repair per season (see the script's
  docstring); ran against season 2026-07, corrected 7,404 of 26,467 groups. (2)
  `QBhelperfunctions._cwl_self_heal_league_rank`, wired into `update_cwl_group_stats`'s
  `cwl_ended=1` short-circuit — every time an ended group's standings are served, it
  cross-checks the frozen `league_rank` against the current live league of any group member
  ranked outside the top-3/bottom-2 band (a rank no promotion/demotion rule version can move),
  using `clan_name_cache` only (no API calls). Only trusted within a bounded window after the
  season ends (until roughly when the *next* season's own promotions would apply — past that,
  "current league" may reflect a later season, not this one). Corrections bypass the freeze via
  `db_manager.update_cwl_league_rank(..., force=True)` — a new parameter that drops the
  `cwl_ended` guard specifically for this already-verified corrective path, never for the
  original derivation path the guard was built to constrain.
  **Root-cause fix, replacing the `.state` gate above**: the `.state`-based gate treated a
  symptom, not the disease. The actual defect was that `_process_league_group_response` had no
  concept of "first time seeing this group" vs. "re-processing a group already recorded" — the
  same "trust any member's current league" logic ran on *every* call, gated only on whether the
  API currently reported the season as active. The real fix: only ever populate `league_rank`
  when `db.cwl_group_exists(group_id, season)` reports no row existed before this call. That is
  the one moment every member is *guaranteed* to share one league — a freshly-discovered group
  is necessarily still within its own active season, no `.state` inspection needed. An
  already-known group's `league_rank` is now never touched again by this function, regardless
  of what the API reports; `update_cwl_group_stats`'s self-heal remains the only other path that
  can touch it later, and only via the verified safe-rank cross-check. This also simplified the
  fallback: raw_data → fresh `clan_name_cache` entry (8-day staleness check, kept — a cached
  value can be stale from long before this brand-new group even without any season-timing
  concern) → exactly one `get_clan()` call if nothing fresh is cached. New
  `db_manager.cwl_group_exists()` method. Tests replaced:
  `tests/unit/test_cwl_league_rank_season_gate.py` (tested the now-removed `.state` gate) →
  `tests/unit/test_cwl_league_rank_new_group_gate.py` (9 tests for the new-group gate).

### 2026-04-07: Index Cleanup + Partial Index (Complete ✅)
- Dropped 5 legacy duplicate indexes (exact duplicates of idx_wa_*/idx_ws_* indexes added earlier):
  `idx_war_attacks_clan`, `idx_war_attacks_player`, `idx_war_attacks_war`,
  `idx_war_summary_clan`, `idx_war_summary_date`

### 2026-05-15: player_name_index + /whois Name Search (Complete ✅)
- New table: `player_name_index(player_tag PK, player_name, last_seen)` (~125 K rows on prod)
- Replaces O(50 M) `LIKE '%substr%'` scan with an in-memory O(n) Python scan over ~125 K entries
  (<5 ms vs 50–100 s on server-machine).
- Loaded at startup into `CACHE.player_name_index` via `load_player_name_index_sync()`.
- Maintained by `_upsert_player_name_index_in_conn()` inside all war write paths.
- Sentinel rows (attack_order=0) ARE included (changed from excluded, also 2026-05-16: see below).
- Backfill script (one-time use, deleted after completion): `backfill_player_name_index.py`
  (offline, idempotent, ~60–120 s).
- Also removed `backfill_cwl_round_numbers()` from db_manager (was a post-season safety net now
  obsolete as all future CWL seasons start with round tracking active).
  Also removed `idx_ws_cwl_round_backfill` index (only used by the removed method).
  Also removed the Phase-3 call site in `ClashControl.py` and a stale comment in `cache_manager.py`.
- 1347 tests passing after player_name_index; 1317 after backfill removal (same session).

### 2026-05-16: player_name_index — Sentinel Inclusion + API Name Sync (Complete ✅)
- Sentinel rows (attack_order=0) now included in player_name_index upserts (changed from excluded);
  ensures players who miss all attacks still appear in /whois name searches.
- New method: `update_player_name_index_sync(updates: List[Tuple[str,str,str]])` — batch-upsert
  triggered by `coc_cache.update_player_info_in_user_accounts()` when a live API member.name
  differs from the stored player["player_name"]. Uses same ON CONFLICT / WHERE excluded.last_seen
  > stored guard so API-sourced names always supersede older war-history names.
- Logs `[PLAYER-NAME-UPDATE]` per tag and `[PLAYER-NAME-INDEX]` summary per clan cycle.
- 1352 tests passing.

### 2026-05-17: players_tracked_count in DB Statistics (Complete ✅)
- `get_global_db_statistics_sync()` now returns `players_tracked_count`:
  `SELECT COUNT(*) FROM player_name_index`.
- Surfaced in `/status` command under Database Statistics.
  These doubled INSERT overhead on `war_attacks` (5.6M rows) and `war_summary` (265K rows)
  for zero lookup benefit — covered by the newer composite indexes.
- Added partial index `idx_wa_zero_attacks ON war_attacks(attack_order) WHERE attack_order = 0`
  Used by `get_global_db_statistics_sync()` to count real attacks via subtraction
  (total_rows − missed-attack rows) instead of a 5M-row filtered scan.
- All changes are idempotent: `DROP INDEX IF EXISTS` / `CREATE INDEX IF NOT EXISTS`

### 2026-07-30: Leaderboard "scope=all" — Cross-Clan Player History (Complete ✅)
- New method `get_player_attack_history_sync(player_tags, month, year)`: same aggregation as
  `get_clan_attack_history_sync()` but filtered by `WHERE player_tag IN (...)` instead of
  `clan_tag = ?`. Uses `idx_wa_player_tag_date(player_tag, date)` (added 2026-07-30, see below)
  — one index range scan per player tag scoped to the requested month, not a full-table scan.
- `WarID` is returned as the composite `"{clan_tag}::{war_id}"`. Reason: `war_id` is only unique
  per `(war_id, clan_tag)` pair — it's derived from the *opponent* tag + date, from that clan's
  own point of view (see `war_id = f"{opponent_tag}_{start_dt_compact}"` in
  `QBhelperfunctions.py`) — so two different home clans can coincidentally collide on the same
  war_id string (e.g. both fought the same opponent on the same day). The composite key avoids
  merging two unrelated wars into one `Wars_Count` entry when aggregating across clan_tags.
- `get_war_summaries_sync(clan_tag, ...)` now accepts `clan_tag=None` to query CWL-season summary
  rows across every clan_tag (needed to resolve `cwl_season` filtering for the cross-clan query
  above, since `war_summary` rows also carry their own `clan_tag`).
- Purpose: the `/leaderboard` command's new `scope="all"` option (default) credits a player
  currently rostered in a tracked clan for wars fought while registered to a clan that is no
  longer tracked/subscribed (e.g. they switched clans mid-month). `scope="own"` restores the
  previous per-clan-only behavior. See `QBhelperfunctions._load_history_rows()` /
  `calculate_leaderboard(scope=...)` for the dispatch, and `QBdiscordcmds.leaderboard()` for how
  the current roster (`CACHE.coc_clan_cache.get_clan()`) is resolved per target clan/family.
  **2026-09-23:** this player-only behavior is now `scope="members"`; the new default
  `scope="all"` is `"own"` ∪ `"members"` (past members listed too), deduped on
  (player, `"{clan_tag}::{war_id}"`) — see CODE_STRUCTURE.md § /leaderboard.
- Chunks the player-tag `IN (...)` clause at 400 tags per query to stay under SQLite's default
  host-parameter limit even for large clan families.
- Not cached across calls (unlike `_load_history_filtered`'s per-clan history_cache). Until
  2026-09-23 only the manual `/leaderboard` command reached it; since then the scheduled
  subscription posts use scope "all" too, so it runs once per history subscription per month
  shown, every cycle — measured on the PROD snapshot: ~30 ms warm / ~90 ms cold per cycle for
  all 37 history subscriptions (1776 roster tags), plus ~1.5 ms for the rosters themselves
  (user_players.current_clan_tag, idx_user_players_clan_tag). No CoC API call is involved.
- 1457 tests passing.

### 2026-07-30: Leaderboard scope="all" Perf Fix — Composite Index + Parallel Roster Fetch (Complete ✅)
- Reported symptom: `/leaderboard` (scope="all", the new default from the entry above) took
  *minutes* to respond on prod, not the sub-second DB query expected from an indexed lookup.
  Root-caused to two separate issues, both fixed:
  1. **DB query**: `get_player_attack_history_sync()`'s `WHERE player_tag IN (...) AND date
     BETWEEN ...` only had `idx_wa_player_tag(player_tag)` to work with — a single-column index.
     SQLite narrowed to the right player_tag via the index, but then had to rowid-fetch *every*
     row that player ever has in `war_attacks`, across all time, just to discard everything
     outside the requested month. For a long-tenured player with a large history, multiplied by
     every player_tag in a family's roster, that's a lot of avoidable I/O.
     Fix: added composite index `idx_wa_player_tag_date(player_tag, date)` to both the main and
     history `war_attacks` schemas. **Note (2026-07-30, superseded below):** this was originally
     built inline inside `initialize()`'s awaited schema-creation path — that caused a startup
     hang on prod; see the entry below for the corrected background-build approach.
     The old single-column `idx_wa_player_tag` is deliberately **kept, not dropped** — `war_attacks`
     has ~5.6M rows, and `DROP INDEX` on a table that size is slow enough that it belongs in
     nightly maintenance, not something to run unconditionally on every connection open/startup
     the way `CREATE INDEX IF NOT EXISTS` safely can. Added `idx_wa_player_tag_date` to
     `major_indexes` in `run_nightly_maintenance_routine()`'s REINDEX list.
     **Superseded 2026-10-17 (tracker #0155):** `idx_wa_player_tag` is no longer created and
     nightly maintenance drops it once; `major_indexes` and the routine REINDEX are gone — see
     "2026-10-17: Nightly maintenance without routine REINDEX" below.
  2. **Roster fetch (the dominant cost in practice)**: `QBdiscordcmds.leaderboard()`'s scope="all"
     roster resolution awaited `CACHE.coc_clan_cache.get_clan()` **one clan at a time in a plain
     for-loop**. A cache miss/expiry there is a live CoC API call — with no clan/family filter
     given (the common case: a channel's full set of subscribed clans/families), that's a
     sequential chain of live API calls, one per constituent clan, which is exactly what turned
     into minutes. Fixed by deduplicating every distinct constituent clan across all requested
     tags up front and fetching them all in a single `asyncio.gather(..., return_exceptions=True)`
     batch — the same pattern already used by `ui_clan_management.py`'s guild-clan refresh.
  Files: clashcontrol/db_manager.py (composite index ×3 creation sites + major_indexes),
  QBdiscordcmds.py (parallel roster gather).
  Tests: 1464 passed (up from 1462; +2 new tests — composite index exists + is chosen by the
  query planner via EXPLAIN QUERY PLAN). pyright: 0 errors.

### 2026-07-30: Startup Hang Fix — Composite Index Build Moved to Background Task (SUPERSEDED — see next entry ⚠️)
- Reported symptom: after the perf fix above shipped, the bot failed to start on prod at all —
  `❌ Startup login timed out after 60 seconds (includes DB init + CoC API authentication)`. Logs
  showed the hang starting right at `[DB-SCHEMA] Verifying war_attacks table + indexes...` with
  nothing further for the full 60s.
- Root cause: `idx_wa_player_tag_date` (added above) was created via `await self._conn.execute(...)`
  inside `_create_schema()`/`_create_history_schema()`, which are awaited synchronously inside
  `WarHistoryDB.initialize()` — itself awaited inside `startup_login()`, which
  `ClashControl.py`'s `on_ready()` wraps in `asyncio.wait_for(..., timeout=60.0)`. Building this index
  for the FIRST time on `history.war_attacks` (~5.6M rows) is a full table scan + sort that takes
  minutes on server-machine/SATA storage — far more than the 60s login budget. Every subsequent
  restart would have been instant (`CREATE INDEX IF NOT EXISTS` is a cheap metadata check once the
  index exists) — it was purely the one-time build that broke startup.
- Fix:
  1. Removed the inline `CREATE INDEX ... idx_wa_player_tag_date` calls from `_create_schema()`
     (main) and `_create_history_schema()` (history) entirely — these async methods no longer
     touch this index at all.
  2. Added `WarHistoryDB._build_composite_indexes_background()`: checks for the index on both
     `main.*` and `history.*` (cheap `sqlite_master`/`history.sqlite_master` lookup) and builds
     whichever is missing, using a dedicated plain `sqlite3` connection opened via
     `asyncio.to_thread` — same pattern as `run_nightly_maintenance()`'s `_run()`. Uses the same
     server-machine-safe pragmas as maintenance (`temp_store=FILE`, 128 MB `cache_size`) rather
     than the hot-path pragmas (`temp_store=MEMORY`, 8 GB `mmap_size`) — building a composite
     index over millions of rows needs an external sort, the same RAM profile as `VACUUM`, and the
     hot-path pragmas risk the OOM-kill scenario already documented for `VACUUM` above.
  3. `initialize()` schedules this via `asyncio.create_task(...)` (fire-and-forget, NOT awaited)
     as its very last step, after the sync connection pool is built. `initialize()` therefore
     returns immediately regardless of table size — Discord login, cache loading, and the rest of
     `on_ready()` all proceed without waiting on the index build.
  4. `_create_history_schema_sync()` (the sync/pool-fill helper, also used by tests and migration
     scripts) gained a `build_expensive_indexes: bool = True` parameter.
     `_SyncConnectionPool._create_conn()` passes `False`: pool-fill (`_fill()`) runs *synchronously
     on the event-loop thread* inside `initialize()` (it's plain blocking Python, not awaited) — if
     it tried to build this index too, the entire bot process would freeze for the full build
     duration (worse than the original bug, which only broke one coroutine's timeout). Tests and
     standalone migration/diagnostic scripts keep the default `True` — their DBs are small/fresh,
     so building inline there is fine and expected.
  - Correctness is unaffected either way: absence of the index just means queries fall back to the
    slower `idx_wa_player_tag` single-column index (rowid-fetch + filter) until the background
    build finishes — a temporary performance cost, never wrong results.
  Files: clashcontrol/db_manager.py.
  Tests: 1466 passed (up from 1464; +2 new — `build_expensive_indexes=False` skips only the
  composite index, and the background task actually builds it on both schemas after `initialize()`
  returns). pyright: 0 errors.

### 2026-07-30: Startup Hang Fix, Take 2 — Composite Index Build Moved to `nightly_db_maintenance()` (SUPERSEDED — see next entry ⚠️)
- The background-task fix above (fire-and-forget `asyncio.create_task`) shipped, and the bot
  started correctly — but immediately afterward, live production logs showed PHASE-1's clan-fetch
  writes failing en masse: `[DB-WRITE-THROUGH] Failed to persist clan #...: database is locked`,
  cascading into `WarDataFetchError` for every affected clan.
- Root cause: moving the build off the event loop via `asyncio.to_thread` only solved *that*
  problem. `CREATE INDEX` is a write transaction that holds SQLite's single writer lock (even in
  WAL mode, only one writer at a time) for its *entire* build — which thread runs it is irrelevant.
  The background task opened its own raw connection with zero coordination with the rest of the
  app: no pool drain, no `db_maintenance_mode` flag, nothing. It started building
  `idx_wa_player_tag_date` on `history.war_attacks` at the exact moment `periodic_main()`'s
  PHASE-1 was doing parallel live-clan-data writes for ~1555 clans — every one of those writes
  hit the lock and failed once its (short, hot-path) `busy_timeout` expired.
  **General lesson: `asyncio.to_thread`/a background task only keeps a blocking DB operation off
  the event loop. It does nothing to stop that operation from locking out every other writer in
  the app for its full duration — for anything that takes longer than a moment, that coordination
  has to be explicit (pool drain / maintenance-mode flag / scheduled low-traffic window), not
  assumed away by "it's a background task now".**
- Fix: removed the background task entirely (and `_composite_index_build_task`). `initialize()`
  now calls `_warn_if_composite_index_missing()` — a cheap **read-only** `sqlite_master` check
  that only logs a warning if the index is missing, never writes anything. The actual
  `CREATE INDEX` moved into `nightly_db_maintenance()`'s `_run()`, as a new "Step 1.5" right after
  the WAL checkpoint and before REINDEX/VACUUM — the one place in this codebase that already:
  1. `self._pool.drain(timeout=120)`s first — waits for in-flight sync workers to finish, then
     makes new `pool.acquire()` calls raise a clean `RuntimeError` ("draining for maintenance")
     instead of racing for the lock and failing with a raw `OperationalError`.
  2. Sets `QBcore.db_maintenance_mode = True` — blocks Discord commands with a friendly message
     for the duration.
  This runs automatically on the next scheduled nightly maintenance. To build the index sooner
  without waiting for that schedule, trigger maintenance manually via the `/admin` "Optimize DB"
  action or `clashcontrol/scripts/run_db_maintenance_now.py` — both call the same
  `nightly_db_maintenance()` method, during a time of your choosing rather than immediately after
  a live restart.
  Files: clashcontrol/db_manager.py.
  Tests: 1467 passed (up from 1464 net; replaced the background-task test with
  `test_initialize_never_builds_composite_index_itself` and added
  `test_nightly_maintenance_builds_missing_composite_index`). pyright: 0 errors.

### 2026-07-30: Startup Ordering Fix (Final) — DB Init Sequenced Strictly Before CoC Login (Complete ✅)
- The maintenance-deferred fix above worked, but had a real usability cost: a fresh deploy
  wouldn't get the leaderboard scope="all" perf benefit until the next scheduled nightly run (or
  a manually-triggered one) — and it meant "ensure schema is fully up to date" was split across
  two different code paths (`_create_schema()` for everything except this one index, and
  `nightly_db_maintenance()` for this index alone) for no reason a future maintainer could infer
  from either file in isolation.
- **Root insight**: the actual danger was never "building this index inline" — it was that other
  code (`periodic_main()`'s PHASE-1) was already writing to the DB concurrently by the time the
  build ran. Fix the ordering, not the index.
- Fix: added `ClashControl.initialize_database()`, called as a new "Step 1.5" in `on_ready()` — strictly
  BEFORE Step 2 (CoC login) and, since `periodic_main()` only starts later in the same
  initialization sequence, strictly before any other code path in the app could possibly write to
  the DB. It:
  1. Calls `WarHistoryDB.initialize()` under its own `asyncio.wait_for(timeout=1800.0)` — 30
     minutes, generous enough for a legitimately slow first-run migration, but bounded so a
     genuinely stuck migration doesn't hang forever silently. This is now fully decoupled from the
     CoC-login timeout, which stays a tight 60s in `on_ready()`'s Step 2 (pure API auth has no
     legitimate reason to be slow).
  2. Sets `QBcore.db_maintenance_mode = True` for the duration — the same flag
     `nightly_db_maintenance()` already uses, so Discord commands get the existing friendly
     "maintenance in progress" message instead of erroring. Discord's gateway connection is already
     established by the time `on_ready()` runs (that's what triggers `on_ready()` in the first
     place), so the bot still shows "online" throughout — only command *execution* is gated.
  `startup_login()` had its DB-init block removed entirely — it's now purely CoC client
  creation + login, decoupled from database concerns.
- `idx_wa_player_tag_date` moved back inline into `_create_schema()` (main) and
  `_create_history_schema()` (history) — built exactly the same way as every other index in this
  codebase, with no special-casing. It's safe now purely because of *when* `initialize()` runs,
  not because of anything clever inside `_create_schema()` itself. Logs the elapsed time only when
  a build exceeds 5 seconds, so a normal (post-first-run) restart stays quiet.
- Removed `nightly_db_maintenance()`'s "Step 1.5" create-if-missing block from the entry above —
  redundant now that `initialize()` always guarantees the index exists before maintenance could
  ever run. Maintenance's existing REINDEX loop (`major_indexes`, which already lists
  `idx_wa_player_tag_date`) still periodically rebuilds it for fragmentation, same as any other
  index — that's a distinct, ongoing concern from one-time creation.
- `_create_history_schema_sync()`'s `build_expensive_indexes` flag (used by
  `_SyncConnectionPool._create_conn()`, passed `False`) stays as a defensive measure: pool-fill
  runs synchronously on the event-loop thread inside `initialize()`, and must never attempt this
  build itself even though, in the current ordering, `_create_schema()`/`_create_history_schema()`
  (which run first) always beat it to it.
- **General lesson (kept from the previous entry, still the core takeaway)**: a background task
  or `asyncio.to_thread` only keeps a blocking DB operation off the event loop — it does nothing to
  stop that operation from locking out every other writer in the app for its full duration. The
  only real fix for a rare-but-slow exclusive DB operation is controlling *when* it can run
  relative to everything else that might write concurrently: either a dedicated, coordinated
  maintenance window (drained pool + blocked commands), or — better when the trigger is "this
  needs to exist before the app is fully useful anyway" — sequencing it before any concurrent
  writer can exist in the first place.
  Files: ClashControl.py, clashcontrol/db_manager.py.
  Tests: 1467 passed. pyright: 0 errors (ClashControl.py, clashcontrol/db_manager.py).

### 2026-08-01: Disk-Full Incident During First-Ever Monthly Migration — WAL Growth Bounded (Complete ✅)
- **Incident**: The 2026-08-01 03:00 UTC nightly window ran `monthly_history_migration()` for the
  first time against the full accumulated `war_attacks` backlog (~8.3M+ rows past the July cutoff,
  never migrated before this feature existed at this scale). The migration sets
  `PRAGMA wal_autocheckpoint=0` on both `main` and `history` for the *entire* run (by design, to
  avoid random-I/O stalls from checkpointing every 5000-row batch), restoring it + running one
  `wal_checkpoint(PASSIVE)` only in the `finally` block at the very end. For a run that finishes in
  minutes this is fine; for the first run against an 8M+-row backlog it took ~4h45m
  (02:00:29→06:44:54) and never checkpointed once in that window — both WAL files grew unbounded
  the entire time until the volume hit 0 bytes free (`clashcontrol.db-wal` reached 287.9 GB,
  `clashcontrol_history.db-wal` 103.8 GB, on a 457 GB volume otherwise holding only ~48 GB of hot+history
  DB + archive data). The migration errored with `database or disk is full`; the `finally` block's
  own recovery checkpoint then *also* failed for the same reason (`Could not restore
  autocheckpoint/checkpoint: database or disk is full`); `db_maintenance_mode` was still cleared
  and the normal update cycle resumed, immediately cascading into `OSError: [Errno 28] No space
  left on device` on every subsequent DB write and war-file save for the rest of the run.
  A second, independent bug compounded recovery: `monthly_history_migration()` persisted
  `bot_metadata["last_history_migration"] = now` **unconditionally in a bare `try` block outside**
  the main `try/except/finally`, regardless of whether `result` indicated success or `ERROR`. This
  wrongly marked the (failed, partial) migration as done-for-the-month, so
  `ClashControl.is_monthly_migration_due()` would have skipped retrying for the rest of August even
  after the underlying disk-full condition was fixed — no automatic recovery path.
- **Fix 1 (root cause)**: `_migrate_table_batch_by_date()` now runs an unqualified
  `PRAGMA wal_checkpoint(PASSIVE)` (covers both `main` and `history`, non-blocking) every
  `_MIGRATION_CHECKPOINT_INTERVAL_BATCHES` (20) batches — bounds WAL growth to ~100K rows' worth of
  changes regardless of total migration size, while still avoiding a checkpoint on every single
  batch commit.
- **Fix 2**: the final `set_bot_metadata("last_history_migration", ...)` call is now gated on
  `result` not starting with `"[HIST-MIGRATE] ERROR"` — a partial/failed run is never marked done,
  so the next due-check (or a manual re-run) retries automatically. The migration was already
  naturally resumable/idempotent (`_migrate_table_batch_by_date` re-selects whatever rows are still
  below the cutoff on each call) — this fix just stops the false "done" marker from suppressing
  that retry.
- **Recovery tooling**: re-added `clashcontrol/scripts/run_history_migration_now.py` (a prior version of
  this doc's cousin, `CLAN_AND_WAR_CYCLE_ARCHITECTURE.md`, said this had been deleted in favor of
  `run_db_maintenance_now.py` "including" the migration step — that claim was wrong;
  `nightly_db_maintenance()` has never had a migration step, only
  `ClashControl.run_nightly_maintenance_routine()` calls both in sequence, gated by `day == 1`. Restored
  the standalone script so an operator can force-run just `monthly_history_migration()` on demand
  (bypassing the day-of-month gate) to resume an interrupted run without waiting for next month.
- **Recovery procedure for an interrupted migration** (this incident or any future one): 1) stop
  the bot, 2) free enough disk space on the volume holding both DB files for a checkpoint to
  succeed (checkpointing writes the pending WAL content back into the main DB files, so the volume
  needs room for both files to grow by roughly the pending WAL size), 3)
  `python clashcontrol/scripts/run_history_migration_now.py --yes` to resume/finish the migration
  (naturally idempotent — safe to re-run), 4) `python clashcontrol/scripts/run_db_maintenance_now.py --yes`
  to checkpoint + VACUUM/REINDEX + ANALYZE and reclaim the space freed by the migration's DELETEs,
  5) restart the bot.
- Files: `clashcontrol/db_manager.py` (`_migrate_table_batch_by_date`, `monthly_history_migration`),
  `clashcontrol/scripts/run_history_migration_now.py` (new), `clashcontrol/docs/CLAN_AND_WAR_CYCLE_ARCHITECTURE.md`
  (corrected stale claim). All existing tests pass (see changelog.txt for the count).

### 2026-08-01 (same-day follow-up): Time-Budgeted Chunking — Migration No Longer Has To Finish In One Sitting
- **Why**: the disk-full incident above got fixed, but recovery surfaced a second real problem —
  once WAL growth stopped being the blocker, the sheer backlog size was: a live progress check
  showed ~597 rows/sec sustained even on SSD, and ~22.9M `war_attacks` rows still remained after
  the first 8.3M, projecting to ~10h40m to finish in one uninterrupted run. `monthly_history_migration()`
  sets `db_maintenance_mode=True` for its entire duration, blocking all Discord commands — nobody
  can hold a live production bot offline for half a day.
- **Fix**: `monthly_history_migration()` gained a `time_budget_seconds` parameter (threaded through
  `_migrate_table_batch_by_date()` / `_migrate_cwl_table_by_season()` as a `deadline` checked between
  batches/seasons). When the deadline passes, the run stops cleanly — not an error — and returns a
  `"[HIST-MIGRATE] PARTIAL"` result. Also added `batch_size` and `checkpoint_every_batches` as
  first-class tunables (batch_size already existed; checkpoint_every_batches is new) so a one-off
  recovery run with ample free disk can trade checkpoint overhead for throughput.
  **Correctness note**: the "only mark done on success" fix from the entry above used to check
  `not result.startswith("[HIST-MIGRATE] ERROR")` — that would have wrongly treated a PARTIAL result
  as success (PARTIAL isn't an ERROR string either), silently disabling retry exactly like the
  original bug. Replaced with a real `fully_completed: bool` threaded through from each table's
  `(moved, completed)` return tuple — the `bot_metadata` "done" stamp is now gated on that boolean,
  not on string-sniffing the result message. Covered by
  `tests/unit/test_history_migration_time_budget.py`.
- **Automatic-path safety**: without a bounded automatic path, simply restarting the bot mid-backlog
  would immediately re-trigger an *unbounded* `monthly_history_migration()` via `ClashControl.py`'s
  standalone safety-net task (`is_monthly_migration_due()` re-hydrates as "not done" from
  `bot_metadata` on every fresh process, and that check isn't gated by hour==3) — trading a manual
  multi-hour block for an automatic one on every restart. New config
  `CONFIG.history_migration_time_budget_minutes` (env `HISTORY_MIGRATION_TIME_BUDGET_MINUTES`,
  default 90) is now passed to both automatic call sites in `ClashControl.py`
  (`run_nightly_maintenance_routine()`'s Step 0.5 and the standalone safety-net task), so any
  automatic trigger is bounded the same way a manual one would be.
- **Implementation gotcha worth remembering**: the deadline-check code initially used `_time.monotonic()`
  (`_time` being `import time as _time` — the *same object identity* as the real `time` module, not a
  copy). A test that monkeypatched `_time.monotonic` to a fake deterministic clock also silently
  hijacked `asyncio`'s own event-loop scheduler (`base_events.py`'s `_run_once()` calls
  `time.monotonic()` every iteration), producing wildly unpredictable extra ticks and a test that
  measured "0 rows moved" instead of the expected partial progress. Fixed by adding a separate
  module-level `_monotonic = _time.monotonic` reference used only by the migration deadline checks —
  rebinding that name in a test affects only this code, not the shared `time` module. General lesson:
  never monkeypatch an attribute on a module that's also relied on by the async runtime itself
  (`time`, `asyncio`, etc.) — bind a local reference to patch instead.
- **Not done automatically across nights yet**: `is_monthly_migration_due()`'s "claim" (setting
  `CACHE.last_history_migration` the moment it returns due) still means the automatic path only
  fires once per bot-process lifetime per month, even with `time_budget_seconds` now bounding each
  individual firing. **Correction, same day (see next entry)**: this note originally said
  `/admin Execute Nightly Maintenance` could be used to "advance to the next chunk" — that turned
  out to be wrong as written: `/admin` called the same `is_monthly_migration_due()` with the same
  claim behavior, so if an automatic trigger had already claimed the month in-process (e.g. right
  after a restart), `/admin` would silently skip the migration step too, with no error. Fixed below.
- Files: `clashcontrol/db_manager.py`, `clashcontrol/scripts/run_history_migration_now.py`, `clashcontrol/config.py`,
  `ClashControl.py`, `README.md`, `tests/unit/test_history_migration_time_budget.py` (new, 3 tests).
  1470 tests pass.

### 2026-08-01 (second same-day follow-up): `/admin` Can Now Force Another Migration Chunk On Demand
- **Why**: after the mid-recovery VACUUM (this entry's predecessor), the operator asked whether
  `/admin Execute Nightly Maintenance` could be used instead of restarting the bot to advance the
  migration further while it kept serving Discord normally in between. It's wired to do exactly
  that (`QBdiscordcmds.py` already called `run_nightly_maintenance_routine()` with
  `is_monthly_migration_due()`'s result) — but tracing it through surfaced the bug in the entry
  above: if the automatic safety-net had already claimed the month in-memory earlier in the same
  bot process (very likely, since it fires within the first cycle after any restart while the
  backlog remains), a subsequent `/admin` invocation would find `is_monthly_migration_due()` already
  False and silently run archive-move + VACUUM/REINDEX/ANALYZE only, skipping the migration step
  with no indication anything was skipped.
- **Fix**: `is_monthly_migration_due()` gained an `ignore_in_process_claim: bool = False` parameter.
  When True, it bypasses both the `day == 1` gate and the in-memory claim, re-deriving purely from
  persisted `bot_metadata` — i.e. "is there NOT yet a recorded full completion for this calendar
  month", full stop. `QBdiscordcmds.py`'s `/admin` handler now passes
  `ignore_in_process_claim=True`. At the time this entry was first written, the two automatic paths
  (scheduled nightly window, standalone safety-net in `periodic_main()`) were left unchanged — see
  the next entry for why the scheduled path also needed this.
  Tests: `tests/unit/test_is_monthly_migration_due.py` (new, 4 tests) — pins the bypass behavior and
  confirms the automatic-path default is unchanged.
- **Net result**: an operator can now run `/admin Execute Nightly Maintenance` repeatedly (any day,
  any time) to advance a large migration in bounded (`CONFIG.history_migration_time_budget_minutes`)
  chunks while the bot keeps running and serving other commands in between — no SSH/script/restart
  needed for this path specifically, though the CLI script remains available for larger
  batch-size/checkpoint-interval tuning on a dedicated recovery run.
- Files: `ClashControl.py` (`is_monthly_migration_due`), `QBdiscordcmds.py` (admin call site),
  `tests/unit/test_is_monthly_migration_due.py` (new). 1474 tests pass.

### 2026-08-01 (third same-day follow-up): Scheduled Nightly Path Now Auto-Advances the Migration Every Night
- **Why**: the operator asked directly — "if I let the bot run from here, will it do one chunk per
  night automatically until done?" The honest answer at that point was no. The scheduled 03:00 UTC
  nightly task (`_maint_due`, gated on hour==3 + >20h since the last maintenance run — no day
  restriction) already runs every single night regardless of day-of-month. But the migration step
  within it used the DEFAULT `is_monthly_migration_due()` — gated on `day == 1` AND claimed
  in-memory the first time it fires. So on a continuously-running bot process (no restarts), the
  migration would only ever be triggered automatically ONCE per calendar month (whenever first
  claimed — likely immediately after any restart via the standalone safety net), then silently never
  again until day 1 of the following month, regardless of how much backlog remained.
- **Fix**: the scheduled path's migration-due check now uses
  `is_monthly_migration_due(ignore_in_process_claim=True)` — the same bypass added for `/admin` in
  the entry above, reused here. This is safe specifically because the surrounding `if _maint_due`
  block already has its own independent throttle (hour==3 AND >20h since last run), so re-deriving
  "still not done this month" fresh from `bot_metadata` every night naturally caps at once per
  night — no separate spam-guard needed. The standalone safety-net `elif` branch deliberately keeps
  calling the DEFAULT (claiming) `is_monthly_migration_due()` as its own condition, unchanged — that
  branch has no other throttle, and bypassing its claim too would make it re-fire on every ~5-minute
  cycle for as long as backlog remains, reintroducing exactly the "block Discord for hours
  continuously" problem the time-budget feature exists to prevent.
- **Net result**: a bot left running continuously now genuinely advances the migration by one
  bounded (`CONFIG.history_migration_time_budget_minutes`, default 90 min) chunk every night at
  03:00 UTC, with no manual intervention required, until `bot_metadata` shows a full completion for
  the current month — at which point it correctly stops firing on its own. Manual `/admin` triggers
  (previous entry) remain available to advance faster than one chunk/night if desired.
  **Superseded same-day (see two entries below)**: the standalone safety-net branch described above
  as deliberately unchanged was replaced entirely by a much better mechanism — turning "re-firing
  every ~5-minute cycle" from a problem to avoid into the actual design.
- Files: `ClashControl.py` (`periodic_main()`'s migration-due call sites). 1474 tests pass (no new tests —
  covered indirectly by the existing `is_monthly_migration_due()` bypass tests; the branching logic
  itself is exercised by the existing `test_periodic_main_control.py` control-flow suite's pattern,
  not duplicated here since `periodic_main()`'s full loop isn't unit-tested end-to-end — see that
  file's module docstring).

### 2026-08-01 (operational note, no code change): Stale Pre-Fix `bot_metadata` Stamp Blocked Every Automatic Path
- After deploying the `ignore_in_process_claim` fix (two entries above) and restarting the bot
  twice, the operator found the migration still wasn't auto-triggering via any path — scheduled
  window, safety-net, or (had it been tried) `/admin`. Root cause: `bot_metadata["last_history_migration"]`
  still held the value written by the *original pre-fix* failed run from earlier that night
  (`2026-08-01T05:25:59Z`, written by the old unconditional-stamp code before any of today's fixes
  existed). Every variant of `is_monthly_migration_due()` compares this stamp's year/month against
  "now" — both August 2026 — so every path correctly-per-its-own-logic concluded "already done this
  month" even though the real backlog was nowhere near finished.
  **Lesson**: fixing the code that produces a bad value does not retroactively fix a bad value that
  code already wrote before the fix was deployed. This exact stamp had been read and flagged as
  evidence of the original bug much earlier the same night — the follow-up step of clearing it once
  the fix landed was missed until the operator noticed the symptom (automatic paths silently doing
  nothing) and asked directly.
- **Manual fix applied**: `DELETE FROM bot_metadata WHERE key = 'last_history_migration';` run
  directly against the live DB via `sqlite3` CLI (safe with the bot running — single statement,
  well within `busy_timeout`). No code change — this is a one-time data correction, documented here
  so a future incident with a similar shape (persisted "done" state written before a fix, not
  cleared after) is recognized faster.

### 2026-08-01 (fourth same-day follow-up): Opportunistic Per-Cycle Migration Chunking (SUPERSEDED — removed 2026-09-01 ⚠️)
- **Why**: operator proposal — the update cycle already sleeps for the unused remainder of
  `SLEEP_INTERVAL` after each cycle (~4-4.5 min idle out of a 5-min default interval, cycles
  typically taking under a minute). Rather than only advancing the migration in one large chunk a
  night (or relying on a rare safety net), spend that already-idle time on migration too, using the
  exact same time-budget/chunking machinery already built for the other paths.
- **Fix**: the old standalone safety-net `elif` branch (default `is_monthly_migration_due()`, fires
  rarely, only once per process per month) was replaced with an opportunistic chunk branch: fires on
  *every* cycle where `_migration_due` (the `ignore_in_process_claim=True` check computed once per
  cycle, shared with the `if _maint_due` branch above it) is true, bounded to
  `CONFIG.history_migration_cycle_chunk_minutes` (default 4 min) via the same
  `asyncio.create_task()` + `QBcore.db_maintenance_idle_event` clear/set pattern the nightly-window
  branch already uses — reuses 100% existing infrastructure, no new synchronization primitives.
  Since the sleep-wait already runs concurrently with whatever background task was launched, and the
  chunk is deliberately sized to usually finish within the idle window, the existing
  `db_maintenance_idle_event` gate at the end of the sleep-wait mostly finds it already set (little
  to no actual blocking of the *next* cycle) — restoring the validity of that gate's original "normally
  already set" comment, which the once-a-night 90-minute chunks had been violating.
  This branch is a strict superset of the safety net it replaced (fires on any day, any time, not
  just as a rare once-a-month fallback), so nothing was lost by removing it.
- **Trade-off, stated plainly**: while a real backlog remains, this means Discord commands
  (`db_maintenance_mode`) are blocked for roughly `chunk_minutes` out of every `SLEEP_INTERVAL`
  cycle — i.e. *mostly* blocked with brief ~cycle-duration windows of availability, rather than
  *mostly* available with one longer nightly block. In exchange, total backlog completion time drops
  roughly in proportion to how much of the idle window gets used (e.g. ~4 of ~5 idle minutes per
  cycle vs. ~90 of ~1440 minutes per night is roughly an order of magnitude more throughput).
  Self-limiting: once `is_monthly_migration_due()` reports done, the branch's condition is false and
  it costs nothing — for routine future months (one month's worth of newly-aged-out data, not a
  multi-year backlog), this will likely complete within the first cycle or two, making the
  "mostly blocked" state last minutes, not days. Set `HISTORY_MIGRATION_CYCLE_CHUNK_MINUTES=0` to
  disable and fall back to the once-a-night-only cadence if this trade-off isn't wanted.
- Files: `ClashControl.py` (`periodic_main()`), `clashcontrol/config.py` (new
  `history_migration_cycle_chunk_minutes` + env var), `README.md`. 1474 tests pass (same rationale
  as the entry above for no new dedicated test — `periodic_main()`'s loop isn't unit-tested
  end-to-end).

### 2026-08-01 (fifth same-day follow-up): `/admin` Migration Budget Decoupled From the Scheduled Nightly One (SUPERSEDED — re-coupled 2026-09-01, see entry (d) ⚠️)
- **Why**: operator noticed `run_nightly_maintenance_routine()` is shared verbatim between the
  scheduled 03:00 UTC task and the `/admin` "Execute Nightly Maintenance" command — both were using
  the same `CONFIG.history_migration_time_budget_minutes` (90 min) for the migration step. That's
  fine for the fire-and-forget scheduled task, but wrong for `/admin`: it's an interactive,
  user-awaited command whose actual purpose is the maintenance steps (WAL checkpoint / VACUUM /
  REINDEX / ANALYZE), not migration progress — the opportunistic per-cycle chunk (entry above)
  already carries the bulk of that automatically. A 90-minute wait on an interactive command is also
  a functional risk: `QBdiscordcmds.py`'s own comment already notes the Discord interaction token
  expires after ~15 minutes, so a long migration chunk risks the reply silently failing to send.
- **Fix**: `run_nightly_maintenance_routine()` gained an optional `migration_time_budget_seconds`
  parameter (defaults to the existing scheduled-nightly value when not given, so the scheduled
  caller in `periodic_main()` is unaffected). The `/admin` handler now passes a new, separate,
  much shorter budget: `CONFIG.history_migration_admin_budget_minutes` (env
  `HISTORY_MIGRATION_ADMIN_BUDGET_MINUTES`, default 1 min).
- **Net result**: `/admin Execute Nightly Maintenance` now stays fast and focused on its actual
  job — a quick 1-minute migration nibble (if due) followed by the real maintenance steps — instead
  of potentially hanging for up to 90 minutes on migration before the interaction can even be
  replied to. The scheduled nightly task and the opportunistic per-cycle chunk are both unaffected.
- Files: `ClashControl.py` (`run_nightly_maintenance_routine`), `QBdiscordcmds.py` (admin call site),
  `clashcontrol/config.py` (new `history_migration_admin_budget_minutes` + env var), `README.md`.
  1474 tests pass.

### 2026-08-01 (sixth same-day follow-up): Fast Bulk Migration Mode — Drop Indexes, Bulk Move, Rebuild
- **Why**: with WAL growth and chunking both fixed, the operator asked why the batched path still
  only moved ~900-1000 rows/sec on SSD when the underlying backlog was only ~10 GB — data that size
  should copy in minutes on SSD, not the ~5-7 hours the current rate implied for the remaining ~19M
  rows. Root cause: `war_attacks` carries 5 secondary indexes on EACH schema (`idx_wa_player_tag`,
  `idx_wa_war_clan`, `idx_wa_clan_date`, `idx_wa_zero_attacks`, `idx_wa_player_tag_date`) plus the
  UNIQUE(war_id, player_tag, attack_order) constraint index. Every row moved was paying 6 B-tree
  updates inserting into `history` and 6 more deleting from `main` — 12 index updates per row is
  what actually limited throughput, not disk I/O; raw sequential I/O for ~10 GB on SSD would indeed
  take minutes, not hours.
- **Fix**: new `WarHistoryDB.fast_bulk_history_migration(chunk_size=1_000_000)` — temporarily drops
  the 5 secondary indexes on BOTH `main.war_attacks` and `history.war_attacks` (never the UNIQUE
  constraint — `INSERT OR IGNORE`'s idempotency depends on it), migrates `war_attacks` in large
  single-commit chunks (default 1M rows, each still individually checkpointed) instead of 5000-row
  batches, then rebuilds every dropped index in one efficient sorted `CREATE INDEX` pass each —
  dramatically cheaper than millions of incremental per-row updates. `war_summary`/CWL tables keep
  using the existing batched methods (much smaller volume, not the bottleneck).
  New helper `_bulk_move_chunk()` finds each chunk's upper `id` bound via `OFFSET`-based keyset
  pagination (`SELECT id ... ORDER BY id LIMIT 1 OFFSET chunk_size-1`) rather than either (a) an
  `IN (...)` list of a million ids — would exceed SQLite's default bound-parameter limit
  (~32,766) — or (b) `LIMIT`/`ORDER BY` on `DELETE`, a non-default SQLite compile-time option not
  guaranteed available.
- **Safety**: this mode strictly REQUIRES the bot to be stopped — dropping `main.war_attacks`'
  indexes, even briefly, would badly degrade any concurrent live query against it (unlike the
  routine batched path, which never touches `main`'s indexes for exactly this reason). Dropped
  indexes are rebuilt in a `finally` block regardless of success or failure, so an interrupted or
  errored run never leaves a restarted bot with degraded query performance. Each chunk remains its
  own committed transaction (same resumability as the batched path). No `time_budget_seconds` —
  this mode is meant to run once, to completion, with chunk size (not a time budget) as the safety
  valve bounding uncheckpointed WAL growth.
- **CLI**: `run_history_migration_now.py --fast [--fast-chunk-size N]` — ignores
  `--batch-size`/`--checkpoint-every-batches`/`--time-budget-minutes` in this mode. Confirmation
  prompt (without `--yes`) is fast-mode-specific, emphasizing the bot-stopped requirement.
- Files: `clashcontrol/db_manager.py` (`fast_bulk_history_migration`, `_bulk_move_chunk`,
  `_drop_war_attacks_secondary_indexes`, `_rebuild_war_attacks_secondary_indexes`),
  `clashcontrol/scripts/run_history_migration_now.py` (`--fast`/`--fast-chunk-size`),
  `tests/unit/test_fast_bulk_history_migration.py` (new, 4 tests — correctness across chunk
  boundaries, indexes dropped mid-run and rebuilt after, indexes rebuilt even on a simulated
  mid-run error, idempotent re-run). 1478 tests pass.

### 2026-08-02: `fast_bulk_history_migration()` Silent Death Root-Caused — Small tmpfs `/tmp`, Not OOM
- **Why**: the `--fast` run from the entries above died silently partway through recovery (`ps`
  showed the process alive, then gone, with the 5 secondary indexes on both schemas never
  rebuilt). OOM was the leading suspect (the NAS became briefly unresponsive around the same
  time) but was cleanly ruled out: `free -h` showed only 4% memory used, and `dmesg` had no
  OOM-killer signature at all (a real OOM kill produces a very distinctive multi-line block that
  would dominate a `tail -50`, not be absent).
  The actual cause surfaced while manually rebuilding the missing indexes via the `sqlite3` CLI as
  a stopgap: the second `CREATE INDEX` failed outright with `Error: stepping, database or disk is
  full (13)` — even though the data volume itself had hundreds of GB free. Root cause: `CREATE
  INDEX` over a table this large needs real external-sort temp space, and SQLite's default temp
  location (typically `/tmp`) is unrelated to the data volume — on this NAS, `/tmp` is a tmpfs
  (RAM-backed) capped at 4.8 GB. `fast_bulk_history_migration()` never set `SQLITE_TMPDIR` /
  `PRAGMA temp_store_directory`, so it was silently subject to the same tiny limit — almost
  certainly what killed the original run too (SQLITE_FULL raised inside `_rebuild_war_attacks_secondary_indexes()`'s
  per-index `try/except`... except that only explains a logged-and-skipped single index, not the
  total silence observed, so the exact mechanism of the *first* death is still not 100% certain —
  but the tmpfs constraint is confirmed real and reproducible, and is fixed regardless).
  **This was already a known class of problem in this codebase**: `nightly_db_maintenance()`
  already works around it for VACUUM, with a comment documenting a *different* historical incident
  with the same "mystery SIGKILL, no log entry" symptom (an overly large `cache_size` triggering a
  real OOM there) — `fast_bulk_history_migration()` just didn't replicate that existing fix when it
  was added.
- **Fix**: `fast_bulk_history_migration()` now sets `PRAGMA temp_store=FILE` +
  `PRAGMA temp_store_directory=<the DB's own directory>` before touching any index — same pattern,
  same target directory (the data volume itself, effectively unlimited headroom by comparison to a
  4.8 GB tmpfs) as `nightly_db_maintenance()` already uses for VACUUM.
- **Operational workaround** (for anyone hitting `SQLITE_FULL` on a manual `CREATE INDEX`/`VACUUM`
  via the `sqlite3` CLI directly, independent of this code fix): `export SQLITE_TMPDIR=<dir on the
  data volume>` before running `sqlite3` — read directly by the CLI, takes priority over the OS
  default.
- Files: `clashcontrol/db_manager.py` (`fast_bulk_history_migration`).

### 2026-08-09: Manual Maintenance Run Silently Suppressed That Night's Automatic Run
- **Symptom**: nightly maintenance didn't run at all overnight — `qapbot_PROD.log` had zero
  `[NIGHTLY-MAINTENANCE]` lines for the whole day (not a failed/crashed run — the task was never
  spawned in the first place).
- **Root cause**: `periodic_main()`'s scheduled trigger (`_maint_due` in `ClashControl.py`) gated firing on
  `hour == 3 and (now - CACHE.last_db_maintenance) > 20h`. `last_db_maintenance` is shared with
  manual `/admin` Optimize DB / Execute Nightly Maintenance runs — `nightly_db_maintenance()`
  persists it to `bot_metadata` unconditionally, regardless of caller. On 2026-08-08, a manual run
  (testing that day's maintenance-code changes) completed at 17:16 UTC. A later same-evening
  redeploy restarted the bot process; on restart, `CACHE.last_db_maintenance` is `None` in memory,
  so the startup hydration block re-loaded that fresh 17:16 UTC value from `bot_metadata`. At the
  03:00 UTC check that night, only ~9h46m had elapsed since 17:16 UTC — under the 20h threshold —
  so `_maint_due` was `False` and the automatic run silently never fired. Confirmed by directly
  reading `data/clashcontrol.db`'s `bot_metadata` table (`last_db_maintenance` = `2026-08-08T17:16:11Z`)
  and cross-referencing the commit timeline (a maintenance-code commit at 18:42 CEST, final same-day
  redeploy at 19:46 CEST).
  This is a latent design gap, not new breakage: any manual/test maintenance run after roughly
  07:00 UTC, followed by a same-day restart, can suppress that night's scheduled run for up to 20h.
  It's self-healing after 20h pass with no further manual runs near the window, which is why it
  hadn't been noticed before — most manual runs during dev aren't followed by a restart within the
  same night.
- **Fix**: `_maint_due`'s guard now compares UTC calendar dates
  (`CACHE.last_db_maintenance.date() != _now_utc.date()`) instead of elapsed hours — "has
  maintenance of any origin already run today?" This still prevents the original double-fire case
  (a restart within the same 03:00 window recomputes the same date, correctly skips), but is no
  longer sensitive to what time of day an unrelated manual run happened.
- Files: `ClashControl.py` (`periodic_main()`'s `_maint_due` block). 1519 tests pass.

### 2026-08-17: `player_name_index` Scan-Cost Fix + SQLite/FTS5 Search Alternative (Complete ✅)
- **Context**: `CWL_PROD_PERFORMANCE_FIX_PLAN.md` P1 Step 9 + P2 Step 11, following the
  2026-08-16 PROD meltdown (see the CWL Guests-search incident referenced throughout that plan
  doc — a different code path, but the same `player_name_index` table was one of the two
  million-plus-entry structures the incident's uncapped scans walked).
- **Step 9**: `CACHE.player_name_index` values changed from a bare `player_name: str` to
  `(name, name_lower)` tuples, built once at load/write time (`_player_name_tuple()`) instead of
  every reader calling `.lower()` on every one of the ~6.6M entries per search.
  `CACHE.search_player_names()` now also bounds collection to 200 matches before sorting/capping
  instead of scanning to completion first. Found and fixed a matching cost in `/whois`'s OWN
  separate inline scan (`QBdiscordcmds.py` — doesn't call `search_player_names()` at all, needs
  the full match set for its guild-membership reorder) — extracted into
  `_search_player_name_index_sync()`, `asyncio.to_thread()`-wrapped (was running unwrapped on
  the event loop).
- **Step 11**: added a SQLite-backed alternative — `player_name_search(player_tag PK, name,
  name_lower)` (plain table, tag-prefix search) + `player_name_fts` (FTS5, `tokenize='trigram'`,
  name-substring search), gated behind `CONFIG.cwl_use_fts_player_search` (default `False`).
  Feasibility (FTS5 + trigram tokenizer support) confirmed live via SSH on both DEV (SQLite
  3.50.4) and PROD (SQLite 3.45.2) before implementing — both fully support it. Kept in sync by
  the same two writers as `player_name_index` (`_upsert_player_name_index_in_conn` /
  `update_player_name_index_sync`), re-reading the just-upserted `player_name_index` row (not
  trusting the write batch's own value) so a "not newer, skip" outcome there can never leave the
  new tables holding a stale name. One-time idempotent backfill on every startup, guarded by a
  row-count comparison. `CACHE.player_name_index` stays fully loaded/dual-written regardless of
  the flag — explicit safety-net retention for at least one release; dropping it from RAM (the
  actual ~1GB RSS payoff) is a later, separate decision once DEV+PROD burn-in confirms parity.
- **Corrections made to the plan's own draft during implementation** (verified empirically,
  2026-08-17): the plan's `fts5(player_tag UNPREFIXED, name)` doesn't parse — FTS5 has no
  `UNPREFIXED` column option; the real keyword is `UNINDEXED`. FTS5 virtual tables don't support
  `INSERT ... ON CONFLICT DO UPDATE` ("UPSERT not implemented for virtual table") — used
  DELETE-then-INSERT per row instead (`UPDATE ... WHERE <unindexed column> = ?` also works
  against FTS5 directly, confirmed, but delete+insert is simpler when a row may not exist yet).
  Trigram tokenization needs >=3 characters to form even one trigram, so a shorter query
  structurally cannot match anything — `search_player_names_sync()` returns `[]` immediately for
  those. An unquoted needle is parsed as FTS5 query syntax, not literal text (a raw hyphen raises
  "no such column", an unescaped `"` raises "unterminated string") — every query is wrapped in
  FTS5's own literal-string quoting (`"..."`, embedded `"` doubled) before use.
- Files: `clashcontrol/db_manager.py` (schema, backfill, 2 writers extended, 2 new readers:
  `search_player_names_sync`/`search_player_tags_by_prefix_sync`), `clashcontrol/cache_manager.py`
  (tuple shape, `set_player_name()`, rollout-flag delegation), `clashcontrol/coc_cache.py` (writer
  switched to `set_player_name()`), `clashcontrol/web_bridge.py` (guest-search tag-prefix mode
  delegation), `QBdiscordcmds.py` (`/whois` threading fix), `clashcontrol/config.py`
  (`cwl_use_fts_player_search`). 26 new tests (20 in a new `tests/unit/
  test_player_name_search_fts.py`, plus the Step 9 tests and one guest-search delegation test).
  2046 tests pass.

### 2026-09-01 (a): Automatic Hot->History Migration DISARMED — Per-Cycle Chunking Blocked Discord For 14h (Stopgap — superseded same day by (b) below ⚠️)
- **Symptom**: on the 1st of September the monthly migration fired at 02:03 and was still running
  at 16:11 — 114 per-cycle chunks, **zero** of them completing. `QBcore.db_maintenance_mode` was
  True for **9.6 h of a 14.1 h span (68% duty cycle)**, median availability window between blocks
  132 s, with one unbroken 98-minute block at 05:01-06:40 (the 90-minute nightly budget plus a
  452 s VACUUM). Users hit "Database optimization is in progress" on commands as trivial as
  `/ping`. 24,150,000 `war_attacks` rows moved; 13.65 M still below the cutoff and `war_summary`
  (1.52 M) not started when the day's log ended.
- **Root cause — the capacity assumption in the 2026-08-01 "fourth same-day follow-up" entry above
  was wrong by an order of magnitude.** That entry accepted the "mostly blocked" trade-off on the
  prediction that "for routine future months ... this will likely complete within the first cycle
  or two, making the 'mostly blocked' state last minutes, not days." A routine month is now
  **~38 M `war_attacks` rows** (Apr 25.8 M, May 21.4 M, Jun 30.3 M, Jul 37.8 M; 450,613 clans
  tracked, `history.war_attacks` at 102.75 M rows). The data is legitimate — 15 or 30 rows/war
  across 1.79 M wars in two months — the bot simply grew ~5x past the design point. "Mostly
  blocked" is therefore not a transitional state; it is the steady state on the 1st of every month.
- **Contributing — the fixed 4-minute chunk no longer fits the idle window.**
  `history_migration_cycle_chunk_minutes` (240 s) was calibrated when cycles took under a minute.
  On 2026-09-01 the median cycle was 130 s, leaving a 170 s sleep window: **every one of the 114
  chunks overran**, the `db_maintenance_idle_event` gate fired on 114 of 138 cycles, and the cycle
  period stretched 300 s -> 384 s. That is a feedback loop — longer period means more clans due per
  cycle (779 -> 1233), which lengthens PHASE-1, which shrinks the idle window further. The config
  comment already said "keep below the typical idle window", but the value is a constant that is
  never compared against the actual `_effective_sleep`.
- **Contributing — throughput ceiling of ~600-1100 rows/s**, exactly as
  `fast_bulk_history_migration()`'s docstring already documents: each row costs ~6 B-tree updates
  inserting into a 102.75 M-row `history.war_attacks` plus ~6 removing it from a 51.8 M-row
  `main.war_attacks`, i.e. ~60,000 random B-tree operations per 5000-row batch.
- **Stopgap applied (this entry)**: new `CONFIG.history_migration_enabled` (env
  `HISTORY_MIGRATION_ENABLED`), **defaulting to False**, checked at the top of
  `is_monthly_migration_due()`. All three automatic consumers — the 03:00 UTC nightly step, the
  opportunistic per-cycle chunk, and `/admin` Execute Nightly Maintenance — gate on that one
  function, so a single check disarms every automatic path. The rest of nightly maintenance
  (archive move, CWL purge, WAL checkpoint, VACUUM/REINDEX, ANALYZE) is untouched and still runs.
  The check deliberately does **not** write `CACHE.last_history_migration`: claiming a month that
  was never migrated is precisely the stale-stamp failure documented in the 2026-08-01 operational
  note above. `clashcontrol/scripts/run_history_migration_now.py` bypasses the flag by design and remains
  the supported way to advance the backlog under operator supervision.
- **This is a stopgap, not the fix.** Known work still open, roughly in payoff order:
  1. The batched migration does not need to block interactions at all. It holds no exclusive lock —
     5000-row transactions on the async writer connection, while user commands read through the
     separate 8-connection sync pool in WAL mode. It inherited `db_maintenance_mode` from
     `nightly_db_maintenance()`, which genuinely needs it (VACUUM takes EXCLUSIVE and drains the
     pool). Split the flag: a hard block for VACUUM/REINDEX, an advisory one for migration.
  2. Derive the chunk budget from the measured idle window instead of a constant.
  3. Raise throughput: drop only `history.war_attacks`' secondary indexes for the run (main's must
     stay for live queries); use the keyset-range form from `_bulk_move_chunk` instead of
     `id IN (5000 params)`; raise `batch_size` (ceiling 32766 — SQLite's bound-parameter limit);
     add an index on `war_attacks(date)` (the batch SELECT is currently a full `SCAN war_attacks`,
     and 16.1 M August rows sit below the highest remaining July id).
  4. Remove the once-a-month cliff entirely — advance the cutoff daily (~1.2 M rows/night, which
     fits one idle window) rather than 38 M on the 1st. Longer term, month-partitioned history
     files would let each month's rows land in a fresh index-free table built once by
     `CREATE INDEX`, and make retention purges a file delete.
  5. Log interactions rejected by the maintenance guard. There is currently **no** log line when
     the guard turns a user away (only `logging.debug` if the reply itself fails), so a 14-hour
     outage produced zero `[MAINTENANCE-GUARD]` entries in a 596k-line log and surfaced only as
     user complaints.
- **Note on `--fast` for the remaining backlog**: `fast_bulk_history_migration()` is the wrong tool
  once most of history is already migrated. It drops and rebuilds the secondary indexes on **both**
  schemas, so clearing the final 13.65 M rows would rebuild indexes across ~154 M rows. It also
  runs that rebuild with `wal_autocheckpoint=0` still in effect (`db_manager.py` sets it at the top
  of the try block and only restores it *after* `_rebuild_war_attacks_secondary_indexes()` in the
  finally block), so the largest write burst of the run accumulates entirely in the WAL —
  an estimated ~28 GB for these table sizes. And because the rebuild lives in a `finally`, a
  SIGKILL or dropped SSH session leaves `main.war_attacks` with no secondary indexes at all.
  Prefer the normal batched path with `--batch-size 20000` for a supervised catch-up run.
- Files: `clashcontrol/config.py` (`history_migration_enabled` + env var), `ClashControl.py`
  (`is_monthly_migration_due()`), `README.md`, this doc. 3 new tests in
  `tests/unit/test_is_monthly_migration_due.py` (`TestKillSwitch`).

### 2026-09-01 (b): Rolling Nightly Migration — The Redesign the Stopgap Above Was Holding Open (Complete ✅)

Implements all six fixes from entry (a) in one pass, at the operator's request. Plan of
record: `plans/implemented/history-migration-redesign.md`.

**1. The migration no longer blocks Discord interactions.** New `QBcore.db_migration_active`
(advisory) replaces `db_maintenance_mode` for the batched walk. The walk holds no exclusive
lock — short transactions on the async writer connection, while every user command reads
through the separate 8-connection sync pool in WAL mode, where readers never block on a
writer. It only ever set `db_maintenance_mode` because it was copied from
`nightly_db_maintenance()`, which genuinely needs it (EXCLUSIVE lock + drained pool). That
copy-paste cost 9.6 hours of refused commands on 2026-09-01 for a run that never needed to
refuse one. `db_maintenance_mode` is unchanged for VACUUM/REINDEX, schema+index builds, and
`fast_bulk_history_migration()` (which drops `main`'s own query indexes).
Guarded by `tests/unit/test_migration_does_not_block_interactions.py` — if either guard
entry point starts consulting the advisory flag again, the outage class returns and nothing
else in the suite would notice.

**2. Per-cycle chunking deleted outright**, not resized. `CONFIG.history_migration_cycle_chunk_minutes`
and the `elif` branch in `periodic_main()` are gone. With ~1.2M rows/night there is nothing
left for an opportunistic chunk to do, and keeping it would preserve a permanent interaction
with the cycle timing loop for a backlog that no longer exists.

**3. Rolling cutoff.** `_history_cutoff()` now returns
`min(today - CONFIG.history_retention_days, first day of the previous calendar month)`,
default 60 days. **The floor is load-bearing**: the documented contract is "hot always holds
the current + the immediately preceding calendar month", whose oldest retained row can be
**61** days old (day 31 of a 31-day month after a 31-day month — e.g. 2026-08-31, where
2026-07-01 is 61 days back). Plain `today - 60` breaks that contract on 8 dates every 4
years. With the floor it cannot, for any retention value, which is what makes the constant
freely tunable. `tests/unit/test_history_retention_cutoff.py` asserts the invariant over a
4-year sweep, asserts the floor actually binds somewhere (so the sweep is not passing on the
rolling term alone), and pins the 61-day worst case that justifies the floor existing.

**4. Day-by-day walk with a row budget.** `run_history_migration()` replaces
`monthly_history_migration()`: it walks the cutoff one calendar day at a time toward the
target, persisting the reached cutoff to `bot_metadata` after each **completed** day, so an
interruption resumes at day granularity with no rescan. Bounded by
`history_migration_nightly_row_budget` (primary, default 3M — sized so a full CWL day of
~2.2M finishes in one night) and `history_migration_time_budget_minutes` (secondary hard
stop, lowered 90 -> 30 since it no longer gates availability).
- **Bounded by rows, not days**, because daily volume is wildly non-uniform: the 2026-09-01
  hot DB ranged from 37 rows (2026-07-15) to 2,191,245 (2026-08-05). "N days per night"
  would have been meaningless.
- **Empty days are skipped** via an indexed `MIN()` probe (`_oldest_migratable_date(since=)`),
  making the walk O(days-with-data) rather than O(calendar-days). Without it a single stray
  ancient row — a bad backfill, a war file with a broken date — would make every nightly run
  crawl day by day from that row to today for nothing.
- **New `bot_metadata` key** `history_migration_cutoff_reached` (a date), deliberately not a
  reuse of `last_history_migration` (an ISO timestamp compared by year/month). The old key
  answered "did the monthly job run this month", a question the walk no longer asks; a new
  key means no type-punning under a running system and no ambiguity about which writer wrote
  a value. The legacy key is now dead data.

**5. `is_monthly_migration_due()` -> `is_history_migration_due()`.** The two modes
(`ignore_in_process_claim`), the `day == 1` gate and the in-memory claim all existed only to
stop a *monthly* job re-firing within its month. The question is now just
`reached_cutoff < target_cutoff`, derived fresh from persisted state and naturally
idempotent. (The `CONFIG.history_migration_enabled` kill-switch it briefly also enforced was
removed the same day — see entry (d).)

**6. Throughput.** `_migrate_date_window_batched()` replaces `_migrate_table_batch_by_date()`:
- Date **window** instead of "everything below a cutoff", served by the new `idx_wa_date` /
  `idx_ws_date` — the old query planned a full `SCAN war_attacks` (confirmed via
  `EXPLAIN QUERY PLAN`).
- **Keyset id bound** instead of `id IN (?,?,...)`: no 5000-parameter bind, no 5000 rowid
  seeks per statement, and the 32766-parameter ceiling that forced `batch_size=5000` is gone.
  Default batch size raised to 20000, chosen by transaction duration (~1-2s), which is the
  correct knob — a faster engine moving more rows per transaction holds the write lock
  *longer*, not shorter.
- `_explicit_column_list()` hoisted out of the batch loop (~4,800 needless `PRAGMA table_info`
  calls on 2026-09-01).
- Progress logging with rows/sec and ETA. A run that will take hours now says so in its first
  lines.

**7. Rejected-interaction accounting.** The guards previously logged *nothing* when refusing a
user — a 14-hour outage produced zero `[MAINTENANCE-GUARD]` lines in a 596k-line log, and
surfaced only as user complaints the next day. Now rate-limited INFO logging (first refusal
of an episode, then every 25th), from both the slash-command guard and the component guard.

**The `date` indexes are `main`-only, and that asymmetry is deliberate.** The migration queries
`main` by date and only ever INSERTs into `history`; there are no history date-only filters in
the codebase. Building `idx_wa_date` on `history.war_attacks` (~103M rows) would cost 15-40 min,
buy nothing, and — combined with the `main` build — overrun `initialize_database()`'s 1800s
watchdog and fail startup. Cardinal Rule 1 is about **column** parity (positional `SELECT *`
corruption across schemas); an index-set difference cannot corrupt data. The index is also
deliberately absent from `_WAR_ATTACKS_SECONDARY_INDEX_DDL`, which is the "drop for a bulk move,
rebuild after" set — `_bulk_move_chunk()` filters on `date`, so this index should survive a bulk
move rather than be dropped for it.

**Where the index build runs**: inline in `_create_schema()`, i.e. inside
`initialize_database()` (on_ready Step 1.5), before CoC login and before `periodic_main()`.
This is the settled pattern from the 2026-07-30 "Startup Ordering Fix (Final)" entry above, and
it is safe for the reason that entry gives — sequencing, not cleverness: no other code path can
write to the DB at that point. The two superseded attempts recorded there (fire-and-forget
background task; deferral to nightly maintenance) should not be re-derived. One-time cost:
~5-15 min on ~52M rows with commands blocked, and the first update cycle starts that much late
(delayed, not lost — war files persist and the next cycle catches up).

**Two latent `fast_bulk_history_migration()` defects fixed** while in the area, because it is the
documented recovery tool:
- The index rebuild ran with `wal_autocheckpoint=0` still in effect (set at the top of the try
  block, restored *after* the rebuild in the finally). The largest write burst of the whole
  method — 10 `CREATE INDEX` statements across a ~103M-row and a ~52M-row table, an estimated
  ~28 GB of pages — therefore accumulated entirely in the WAL with no checkpoint between any of
  them. Same shape as the 2026-08-01 disk-full incident. The restore now happens *before* the
  rebuild; ordering is the entire fix.
- Its `war_summary` call site used the deleted `_migrate_table_batch_by_date()`; it now calls
  `_migrate_date_window_batched()` with an open lower bound, since the fast path deliberately
  clears everything below the cutoff in one campaign rather than walking days.

**Migration note for the deploy**: there is no backlog. Measured on the 2026-09-01 16:10
snapshot, rows below a 60-day cutoff were **30** for `war_attacks` and **0** for `war_summary`,
`cwl_league_groups` and `cwl_league_rounds`. The 2026-09-01 run was chasing the *calendar-month*
cutoff (2026-08-01), which on the 1st of a month demands hot shed everything older than ~31
days — that is the cliff this removes. Hot now settles at a steady size instead of sawtoothing
down to ~37M on the 1st; see entry (c) below for the final window and its disk figure.

- Files: `clashcontrol/config.py`, `QBcore.py`, `clashcontrol/ui_common.py`, `clashcontrol/db_manager.py`,
  `ClashControl.py`, `QBdiscordcmds.py`, `clashcontrol/scripts/run_history_migration_now.py`, `README.md`.
  New tests: `test_history_retention_cutoff.py`, `test_migration_does_not_block_interactions.py`,
  `test_history_migration_budgets.py` (replaces `test_history_migration_time_budget.py`),
  `test_is_history_migration_due.py` (replaces `test_is_monthly_migration_due.py`).

### 2026-09-01 (c): Retention Window Retuned 60 -> 75 Days So Migration Load Never Lands On A CWL Season (Complete ✅)

Operator observation on entry (b), and it was right: with a 60-day window, data written
during a CWL season migrates **exactly two months later, during the next CWL season** —
stacking the two heaviest jobs the bot has onto the same nights.

`history_retention_days` is not just a disk knob. A row dated `D` migrates `N` days later,
so `N` decides **which days of the month carry the heavy migration**. CWL runs days 1-10 and
produces ~2x the normal daily volume (2026-08-03..08 held 2.0-2.3M rows/day against a ~1.2M
baseline), so the phase relationship matters as much as the size.

Measured over two years of dates:

| N | max cutoff jump | frozen days | CWL-data migration days inside a CWL window |
|---|---|---|---|
| 45 | 17 | 356 | 23 of 23 |
| 50 | 12 | 236 | 27 of 27 |
| 60 | 2 | 4 | **227 of 235** |
| 70 | 1 | 0 | 4 of 240 |
| **75** | **1** | **0** | **0 of 240** |
| 80 | 1 | 0 | 8 of 240 |

**Shortening it makes things dramatically worse, which is counter-intuitive and is the
reason this entry exists.** The operator's first instinct was 50 days — moving CWL data a few
days *before* the next season. But below 61 the calendar floor starts binding (the contract's
oldest retained row can be 61 days old, see entry (b) §3), so the cutoff **freezes** for
roughly a third of all days and then **jumps up to 12 days at once** — and those jumps land
on the 1st of the month. A 12-day jump spanning a full CWL week is ~24M rows in one night, on
the 1st: precisely the cliff this redesign removed.

`N` in **71..78** is the only band that is simultaneously smooth (floor never binds, cutoff
advances exactly 1 day/night, 0 frozen days) and CWL-clean (no CWL-dated row ever migrates
during a CWL season). 74/75 sit at its centre with 4 days of margin on both sides. At 75, CWL
data from month M migrates around days 15-24 of month M+2 — the quiet stretch between seasons.

- **Cost**: hot settles at ~92M rows / ~40 GB instead of ~74M / ~34 GB. Accepted.
- **Guarded**: `tests/unit/test_history_retention_cutoff.py` now asserts both properties
  against whatever `CONFIG.history_retention_days` actually is, and separately pins that 50
  and 60 still reproduce their respective failures — so if a future edit "optimises" the
  constant for disk, the build says why it must not. Verified the guard fails at 50 and 60
  and passes at 75.
- Files: `clashcontrol/config.py`, `README.md`, `tests/unit/test_history_retention_cutoff.py`.

### 2026-09-01 (d): Migration Kill-Switch and the Separate `/admin` Budget Both Removed (Complete ✅)

Cleanup pass over entries (b)/(c), on the operator's reading — and they were right on both.

**`CONFIG.history_migration_enabled` deleted.** It was introduced hours earlier as the
stopgap in entry (a), when the migration was a multi-hour blocking campaign that had to be
stoppable *right now*. After the redesign it guards nothing: the walk is non-blocking,
budgeted, resumable and moves ~1.2M rows a night. There is no state in which you would want
it permanently off — and that is exactly what makes it a hazard rather than a safety net,
because its "off" position silently stops hot-DB retention with nothing to alarm on. A
switch that must never be used, but whose wrong setting is invisible, is worse than no
switch. Removed from `config.py`, `ClashControl.is_history_migration_due()`, `README.md` and the
tests.
- If one is ever genuinely needed, `HISTORY_MIGRATION_NIGHTLY_ROW_BUDGET=0` already is one:
  the walk's budget check is `rows_moved >= row_budget`, so a zero budget breaks on the
  first iteration and the run is an immediate no-op. No dedicated flag required.

**`/admin` Execute Nightly Maintenance now runs the identical routine.**
`CONFIG.history_migration_admin_budget_minutes` (env `HISTORY_MIGRATION_ADMIN_BUDGET_MINUTES`,
1 min) and `run_nightly_maintenance_routine()`'s `migration_time_budget_seconds` override are
both gone. That override existed (2026-08-01, fifth same-day follow-up above) because
migration was a long campaign an interactive command should only nibble at; with a small
nightly job it only made the two callers diverge for no benefit. `/admin` now means "do
tonight's maintenance now", with the same due-check, the same budgets and the same steps.
- The interactive-token risk the short budget hedged against is unchanged and still handled
  where it always was: the caller catches a failed followup and logs the result instead. A
  long VACUUM could already blow the ~15 min token on its own, so the hedge was never
  complete anyway.
- `tests/unit/test_run_nightly_maintenance_routine.py` pins this two ways: a behavioural test
  that the migration step receives the CONFIG budgets, and a **structural** one asserting the
  routine's signature is exactly `(db_mgr, run_migration)` — re-adding a per-caller budget
  parameter is how the two paths drifted apart the first time, and only the signature can
  catch that before it happens.

**Also removed**: a dead `global _capital_districts_fixups` in
`apply_coc_library_patches()` (the outer function never assigns it — only the closure does,
which has its own declaration).

**Left in place deliberately**: `bot_metadata["last_history_migration"]`, the old monthly
timestamp. Nothing reads or writes it any more, so it cannot mislead code — only a human
inspecting the table. Clear it with
`DELETE FROM bot_metadata WHERE key = 'last_history_migration';` if you want the table tidy;
it is not worth startup work.

- Files: `clashcontrol/config.py`, `ClashControl.py`, `QBdiscordcmds.py`, `clashcontrol/coc_health.py`,
  `clashcontrol/scripts/run_history_migration_now.py`, `README.md`,
  `tests/unit/test_is_history_migration_due.py`,
  `tests/unit/test_run_nightly_maintenance_routine.py`.

### 2026-09-01 (e): Nightly VACUUM Would Have Fired Every Night — Trigger Made Proportional (Complete ✅)

Caught on the DEV verification run of entry (b), before it ever reached PROD. The operator
noticed update cycles firing during the migration on DEV and asked what that would mean on
PROD; the cycles turned out to be a DEV artefact, but the question surfaced a real one.

**The DEV run itself was clean.** With `HISTORY_RETENTION_DAYS=45` forcing 17 days of work:
1,766,946 rows walked at 2,750-5,074 rows/s, per-day progress with ETA, marker advancing after
each completed day. It was then interrupted with Ctrl+C *mid-day-17*, which tested the resume
path for free: 400,000 rows of that day in history, 179,465 still in hot, **0 duplicated in
both**, 0 rows left behind from the 16 completed days, and the marker correctly still at
`2026-07-17` rather than advanced past an incomplete day.

**The DEV cycles were not the problem.** `NO_DEV_MODE_UPDATES=true` takes a branch that
`continue`s before reaching the `db_maintenance_idle_event` gate, so those cycles never
consulted it. On PROD that gate holds the next cycle until the whole nightly routine finishes —
pre-existing, intended, and fine.

**The real finding: the VACUUM trigger.** `nightly_db_maintenance()` ran VACUUM when
`freelist_count > 500` pages — 8 MB at a 16 KB page size. That was correct while the
hot->history migration deleted a month of rows once a month: the free list sat near zero the
rest of the time. The rolling migration deletes ~1.2M rows **every** night, freeing ~1.1 GB of
pages every night, so an 8 MB trigger fires unconditionally.

Cost on PROD, per night: ~7.5 min of EXCLUSIVE lock and hard `db_maintenance_mode` Discord
block (measured 452 s on 2026-09-01), plus `VACUUM INTO` rewriting the entire 24-40 GB file to
a new one on NAS-attached SSD. A small nightly re-run of exactly the outage class entries
(a)-(b) exist to remove.

**And it would reclaim nothing.** In steady state the migration deletes ~1.2M rows/day and the
update cycle inserts ~1.2M rows/day, and SQLite reuses free-list pages for new inserts — so the
file does not grow. The free list is **churn, not waste**. VACUUM earns its cost only after a
genuine one-off shrink (a retention change, a catch-up run), which a proportional threshold
still catches while daily churn never reaches it.

**Fix**: `CONFIG.vacuum_freelist_fraction` (default 0.15) with `CONFIG.vacuum_min_freelist_pages`
(500) as an absolute floor for small/fresh DBs:

```python
_vacuum_threshold = max(vacuum_min_freelist_pages, int(page_count * vacuum_freelist_fraction))
_do_vacuum = freelist > _vacuum_threshold or _page_size_migration
```

On the real 24.0 GB PROD copy that is a 3.61 GB threshold against 1.64 GB of actual free list —
so VACUUM correctly does **not** fire, where the flat rule would have. `VACUUM_FREELIST_FRACTION=0`
restores the old always-VACUUM behaviour.

A skipped VACUUM now logs why, at INFO, with the actual and threshold sizes — because a VACUUM
that silently stops happening is precisely the failure mode a proportional threshold introduces.

**Guarded** by `tests/unit/test_vacuum_freelist_threshold.py`, which pins BOTH directions: one
night's churn must not trigger, two nights' must not trigger, a 6 GB one-off shrink must, the
fraction must stay in a defensible 5-30% band, small DBs must fall back to the floor, and a
structural check that the production expression still matches the one the tests restate.
Verified it fails at 0.001 (nightly-VACUUM regression) and at 0.5 (never compacts).

- Files: `clashcontrol/config.py`, `clashcontrol/db_manager.py`, `README.md`, `.env.example`,
  `tests/unit/test_vacuum_freelist_threshold.py`.

### 2026-10-17: Nightly maintenance without routine REINDEX (tracker #0155)
- **Why**: on PROD the nightly run took 2,569-4,106 s (2026-10-14..17). REINDEX of 13 indexes
  cost ~1,900 s every night regardless of churn, with Discord commands blocked; HIST-MIGRATE
  moved only 376-1,008 rows/s and on 10-17 hit its 30-min budget. The next days due (2026-08-03..08,
  CWL) hold 2.0-2.3M `war_attacks` rows each, so at that rate the walk falls further behind
  every night (keeping pace needs ~1,300 rows/s).
- **REINDEX is on demand only.** SQLite B-trees do not degrade from inserts/deletes; the only
  REINDEX this project ever needed repaired a corrupt index (section below). Nightly maintenance
  runs a full `REINDEX` (all indexes, main + history) only when `QBcore.db_reindex_requested` is
  set — by `_DbCorruptionLogWatcher`, a root-logger handler (installed in `initialize_database()`)
  that fires on any ERROR line carrying "database disk image is malformed".
- **Two redundant indexes dropped**: `idx_wa_player_tag` (prefix of `idx_wa_player_tag_date`) and
  `idx_ws_clan_tag` (prefix of `idx_ws_clan_date`), on both schemas (`SUPERSEDED_INDEXES`). No
  longer created at startup; nightly maintenance step 1b drops each once, only where the
  superseding index exists in the same schema. Query plans checked on the PROD copy: the
  composites serve the same lookups at the same speed (e.g. the CWL last-attack seed for 300
  players: 3.3/2.9 s cold before, 2.3/2.4 s after).
- **Measured** on a copy of the 2026-10-17 PROD DBs (DEV machine; 400k `war_attacks` + one day of
  `war_summary` per run, production migration SQL, WAL bytes counted with autocheckpoint off):

  | Variant | rows/s | written per row |
  |---|---|---|
  | as on PROD | 1,224 / 1,264 (warm) | 48-52 KB |
  | cache 256/512 MB | 1,974 | 48 KB |
  | cache 256/512 MB + 100k batches | 2,224 | 36 KB |
  | redundant indexes dropped | 3,688 | 31 KB |
  | dropped + 100k batches | 3,776 | 24 KB |
  | dropped + 100k batches + big cache | 4,062 | 23 KB |

  Each moved row rewrote ~50 KB of index pages: random `player_tag`/`clan_tag` keys put every row
  on a different leaf page of a 40 GB file. Kept as is: the 20k batch (100k writes ~20% less but
  would hold the write lock > 1 min per batch on the NAS while commands still run) and the
  small cache sizes (the swap rule in `config.py`; the gain is small once the indexes are gone).
- The drop frees ~2.6 GB in history (reused by the migration's inserts) and leaves main's free
  list ~11%, under the 15% VACUUM threshold — no surprise VACUUM.
- **Follow-up (2026-10-18, Build 199): running count of `history.war_attacks`.** The global stats'
  `COUNT(*) FROM history.war_attacks` had been scanning the small `idx_wa_player_tag`; after the
  drop it scans `idx_wa_player_tag_date` (47 s on DEV; PROD's stats warm-up went 51 -> 92 s).
  History only grows through the migration, so `_migrate_date_window_batched()` now adds each
  `war_attacks` batch's inserted rows (`INSERT OR IGNORE` rowcount) to `bot_metadata`
  `history_war_attacks_count` in the same transaction, and the stats read it
  (`_history_war_attacks_total()`). A full recount runs when the key is missing or older than
  7 days (`HISTORY_WA_RECOUNT_DAYS`), which also absorbs manual scripts that write history
  directly; a recount during a running migration is used but not stored.
  `fast_bulk_history_migration()` deletes the key first.
- **Follow-up (2026-10-19, Build 202): time budget 30 -> 60 min.** First PROD night without the
  two indexes: 652 rows/s (DEV gained ~3x, PROD only ~1.45x), i.e. ~1.2M rows per 30 min — below
  the ~1.2M/day baseline and far below the 2.0-2.3M-row CWL days. 60 min moves ~2.3M. The value
  is set in `.env` (`HISTORY_MIGRATION_TIME_BUDGET_MINUTES`), which overrides the code default.
  Update cycles wait for the whole nightly run, so the longer budget delays them, not commands.
- **Follow-up (2026-10-18, Build 198): nightly Step 0.8** (`clans.created_at` back to the first war)
  checks only clans stored within `CLAN_CREATED_AT_WINDOW_DAYS` (30). The full pass took 80-327 s on
  PROD right after the migration to correct 3-20 clans.

### 2026-12-07: Nightly ANALYZE skips war_attacks / war_summary (Build 215)
- **Symptom:** nightly maintenance 14-17 min until 2026-12-05, 30-35 min on 12-06/12-07; Step 3/3 ANALYZE
  went from ~8 s to 939/988 s while commands are blocked (`db_maintenance_mode`).
- **Cause:** SQLite >= 3.46 computes exact row counts in `ANALYZE` even with `PRAGMA analysis_limit=1000` -
  it reads every index of the table (89M-row `war_attacks`, ~7 GB page cache vs ~100 GB data on PROD). 3.45.2
  (PROD before the 12-05 Python/requirements bump) estimated: ~2 s vs 107-185 s cold on the same copy, same
  data. The code did not change; the SQLite library did. A warm second run takes 5-6 s on any version, so
  measure ANALYZE cold (fresh file copy) or you will not see it.
- **Fix:** `analyze_all_but_huge_tables()` (all tables of main + history except `ANALYZE_SKIP_TABLES`),
  then `PRAGMA optimize`.
- **Staleness (the trade-off):** the skipped tables' statistics age. main's war tables are steady (~88M rows),
  but `history.war_attacks` gains ~1M rows/day (~16 %/month; 183M rows on 2026-12-07). Plans tolerate about 2x
  (SQLite 3.45.2 wrote row counts 2x off for months without trouble) but `PRAGMA optimize` only re-analyzes
  after roughly 10x growth (tested: 1,000 rows stayed at 8x, refreshed at 16x), so it will not catch this.
  `log_war_stats_staleness()` compares the row count in `history.sqlite_stat1` with the running count
  (`HISTORY_WA_COUNT_KEY`) every night: `[DB-MAINT] War-table statistics OK/stale: ... (N.NNx)`, WARNING at
  `WAR_STATS_STALE_RATIO` = 1.5x (~2.7 months at the current growth). When it fires: run a cold ANALYZE of
  `war_attacks`/`war_summary` (~16 min on PROD; only the final stat write needs the write lock, so do it on its own
  connection outside `db_maintenance_mode`), or build that as a background job.
- **Rule:** never put an unqualified `ANALYZE` back into nightly maintenance; re-measure ANALYZE cold after any SQLite
  version change (the version is logged at startup as the `SQLite:` line).
