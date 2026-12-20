# Database Architecture (SQLite)

**Status**: Production - Database-only mode (no feature flags)  
**Database**: `data/clashcontrol.db` (hot, SQLite with WAL mode) + `data/clashcontrol_history.db` (history, ATTACHed as schema `history`)  
**Last Updated**: 2026-07-26

---

## Why SQLite?

### Advantages for ClashControl
- **Zero Configuration**: Embedded in Python, no separate server process
- **Few Files**: Easy backup, deployment, server-machine-compatible (two files since the hot/history DB split — see below)
- **ACID Compliant**: Reliable transactions and data integrity
- **Performance**: 10-100x faster for filtered queries vs CSV/JSON parsing
- **Built-in Support**: `sqlite3` module in Python standard library
- **Cross-Platform**: Identical behavior on dev (Windows) and prod (Linux server-machine)
- **Low Overhead**: Perfect for single-instance bot architecture
- **server-machine-Friendly**: WAL mode works reliably on network storage

### When to Consider PostgreSQL
- Multiple concurrent bot instances (sharding by guild)
- Remote database access needed
- Advanced JSONB analytics and indexing
- Web dashboard with concurrent query load
- Multiple developers querying DB simultaneously

**Current Decision**: SQLite is sufficient for 10x current scale. PostgreSQL migration path is straightforward if needed.

---

## Critical Database Configuration

### WAL Mode + Pragmas (MANDATORY)

**Applied on every connection in `db_manager.py`:**

```sql
PRAGMA journal_mode=WAL;          -- Write-Ahead Logging (server-machine-friendly)
PRAGMA synchronous=NORMAL;        -- Balance safety vs performance
PRAGMA busy_timeout=5000;         -- Sync connections: wait 5s for locks (server-machine latency)
                                  -- Async connection uses 30000 (30s) for bulk-write bursts
PRAGMA foreign_keys=ON;           -- Data integrity enforcement
PRAGMA temp_store=MEMORY;         -- Faster temp operations

-- Memory budget: set per schema, NEVER hand-written — always via
-- db_manager.db_memory_pragmas(schema), which reads CONFIG. Retuned 2026-09-07
-- (tracker #0106) when the DB moved from spinning disks to an eSATA SSD and the box
-- started page-fault thrashing. See PERFORMANCE_TUNING.md, "The DB cache strategy,
-- and why the intuitive version is backwards".
PRAGMA cache_size=-32768;         -- main:    32 MB  (anonymous -> can reach HDD swap)
PRAGMA mmap_size=1073741824;      -- main:  1024 MB  (file-backed -> dropped, never swapped)
PRAGMA history.cache_size=-8192;  -- history:  8 MB  } smaller share: not in the per-cycle
PRAGMA history.mmap_size=268435456; -- history: 256 MB } write path, bigger + colder file
```

⚠️ `cache_size` is per-pager and does **not** inherit across `ATTACH`, while an unqualified
`mmap_size` **does** become the default for later-attached databases — so `history` must be
pinned explicitly for both, or the 35 GB cold DB silently inherits `main`'s larger ceiling.
The former values (`cache_size=-65536`, `mmap_size=8589934592` on all 9 connections) were sized
for HDD seek reduction and are what caused the 2026-09-07 incident.

**Why Critical:**
- Production environment on server-machine (`<PROD_BOT_ROOT>`; `data/` and `archive/` typically live on an SSD referenced by `${PROD_DATA_DIR}/data`)
- The SSD location is **optional** — configured via `PROD_DATA_DIR` in `.env`. Defaults to the bot root when not set. Automatically ignored in DEV mode.
- WAL eliminates reader blocking during writes
- Reduces corruption risk on network storage
- 3-10x faster concurrent reads
- Foreign keys maintain referential integrity

---

## Hot/History DB Split

`WarHistoryDB.initialize()` always `ATTACH`es a second SQLite file as schema
`history` (default path derived from the hot path, e.g. `data/clashcontrol.db` →
`data/clashcontrol_history.db`; overridable via `history_db_path`). The `history`
schema gets its own WAL/synchronous pragmas (`PRAGMA history.journal_mode=WAL`,
`PRAGMA history.synchronous=NORMAL`) since ATTACHing does not retroactively
apply the main connection's pragmas.

**Retention model**: `main` (the hot DB) always holds the current calendar
month plus the immediately preceding one in full; everything strictly older
is migrated to `history` a little each night by the nightly maintenance routine
(cutoff computed by `_history_cutoff()` — rolling, see the 2026-09-01 entries in the history file
History). Only the 4 time-series tables are
mirrored on both schemas: `war_attacks`, `war_summary`, `cwl_league_groups`,
`cwl_league_rounds` — all other maindata tables (clans, users, guild_config,
etc.) stay hot-only. Migration walks one calendar day at a time
(`run_history_migration()` -> `_migrate_date_window_batched()`), batched within each day
rather than one giant transaction, so the write lock is never held for long. It sets
`QBcore.db_migration_active` (advisory) and deliberately NOT `db_maintenance_mode` — it
holds no exclusive lock, so it must not refuse Discord interactions.

A second, unrelated retention rule covers the CWL roster tables, which are
hot-only and never mirrored to `history`: `purge_expired_cwl_events()` deletes
whole seasons past each guild's own `guild_config.cwl_retention_months` (`0` =
keep indefinitely, the default). It runs as Step 0.6 of the nightly maintenance
routine, before VACUUM so the freed pages are reclaimed in the same pass. See
[CWL_ROSTER_PLANNING.md](CWL_ROSTER_PLANNING.md) §11 for why it is scoped by season age rather than
by event status, and how the two cross-guild tables are swept referentially.

Queries that need the full time range (e.g. `/whois`, full-history reports)
`UNION`/`UNION ALL` against `main.<table>` and `history.<table>` explicitly.

Code: `clashcontrol/db_manager.py` — `initialize()`, `_create_history_schema()`,
`attach_history_db()`, `_history_cutoff()`, `nightly_db_maintenance()`.

### Gotcha: pragmas are schema-scoped, not connection-scoped

`PRAGMA journal_mode=WAL` (and `synchronous`) apply only to the schema they're run against.
Running the unqualified pragma on `main` BEFORE `ATTACH DATABASE ... AS history` does **not**
affect the newly attached `history` schema — it silently stays on SQLite's default rollback
journal mode, which does an fsync-heavy journal-file create/delete per commit. Barely noticeable
on fast local NVMe, catastrophic on NAS/external-SATA storage (2026-07 incident: a migration ran
at ~2MB/s on the PROD NAS vs ~2GB/hr on a fast Windows dev box).

Fix: after every `ATTACH DATABASE ? AS history`, explicitly run
`PRAGMA history.journal_mode=WAL` and `PRAGMA history.synchronous=NORMAL`. This must be repeated
at EVERY attach site — there is no single global place. As of 2026-07 the 5 sites are:
`initialize()`, `_reconnect()`, `_SyncConnectionPool._create_conn()`, the `_sync_conn()` fallback
path, and the shared `attach_history_db()` helper (used by all `clashcontrol/scripts/*.py` maintenance
scripts). If a 6th attach site is ever added, it needs the same two lines.

Verification trick: after the fix, a `<historydb>.db-wal` file should appear and grow during
writes. Its ABSENCE while writes are happening is the tell-tale sign the schema is still on
rollback-journal mode.

### Incident: silent column-order divergence corrupted every migrated `war_attacks`/`war_summary` row (2026-08-14)

**Root cause.** `main.war_attacks`/`war_summary` and `history.war_attacks`/`war_summary` have
identical column *names* today, but their columns physically sit at different `cid` positions —
because each schema's `CREATE TABLE` text in `db_manager.py` looks the same now, but the two
actual on-disk tables were extended via *separate* `ALTER TABLE ADD COLUMN` sequences at
different points in the project's history, and SQLite always appends a new column at the end of
physical storage regardless of where the `CREATE TABLE` source text places it logically.
`CREATE TABLE IF NOT EXISTS` never retroactively reorders an already-existing table to match
newer code, so nothing about matching CREATE TABLE text today proves the two live tables agree.

`_migrate_table_batch_by_date()`/`_migrate_cwl_table_by_season()` moved rows with
`INSERT INTO history.<table> SELECT * FROM main.<table> WHERE ...` — a bare `SELECT *` matches
source and destination columns by **position**, not name. Every row ever migrated therefore had
its trailing columns written into the wrong destination column, silently, with no error — for the
entire lifetime of the history DB (confirmed 2026-08-14: 100% of `is_cwl=1` `war_summary` rows in
`history` had `war_tag` holding the war *result* string `'win'/'loss'/'draw'` instead of a real
CoC war tag).

**Exact shift, `war_summary`** (`cid` 0-13 — `id` through `cwl_season` — are unaffected; the two
schemas happen to agree up to there):

| cid | `main` column (true meaning) | `history` column label (what actually got written there) |
|-----|-------------------------------|-------------------------------------------------------------|
| 14  | `result`                     | `war_tag` |
| 15  | `date`                        | `end_time` |
| 16  | `clan_lineup_json`            | `state` |
| 17  | `opp_lineup_json`              | `result` |
| 18  | `created_at`                   | `date` |
| 19  | `clan_attacks_used`            | `clan_lineup_json` |
| 20  | `opp_attacks_used`             | `opp_lineup_json` |
| 21  | `war_tag`                      | `clan_attacks_used` |
| 22  | `end_time`                     | `opp_attacks_used` |
| 23  | `state`                        | `round_number` |
| 24  | `round_number`                 | `created_at` |

**Exact shift, `war_attacks`** (`cid` 0-6 — `id` through `th_level` — are unaffected):

| cid | `main` column (true meaning) | `history` column label (what actually got written there) |
|-----|-------------------------------|-------------------------------------------------------------|
| 7   | `attack_order`                | `map_position` |
| 8   | `stars`                        | `attack_order` |
| 9   | `destruction`                  | `stars` |
| 10  | `defender_tag`                 | `destruction` |
| 11  | `max_attacks`                  | `defender_tag` |
| 12  | `missed_attacks`               | `defender_th` |
| 13  | `defensive_stars`              | `defender_map_position` |
| 14  | `created_at`                    | `duration` |
| 15  | `map_position`                 | `is_fresh` |
| 16  | `defender_th`                  | `times_defended` |
| 17  | `defender_map_position`        | `best_def_destruction` |
| 18  | `duration`                      | `max_attacks` |
| 19  | `is_fresh`                      | `missed_attacks` |
| 20  | `times_defended`                | `defensive_stars` |
| 21  | `best_def_destruction`          | `created_at` |

`cwl_league_groups`/`cwl_league_rounds` (the other two migrated tables) were checked the same way
and are **not** affected — their two schemas happen to still agree column-for-column. That was
luck, not a property the code ever verified; see Cardinal Rule 1.

**Why this is recoverable, not lost.** The shift is a pure, deterministic position swap — every
value is still present in the row, just filed under the wrong column name. Nothing needs
reconstructing from an external source for a row that already migrated; each row can be repaired
in place by reading it positionally and rewriting the values under their correct names. A backup
predating this bug (if one exists) is a good independent cross-check for the repair, not a
requirement for it.

**Fix shipped 2026-08-14**: both migration functions now build an explicit, named column list at
runtime (`_explicit_column_list()`, reading `PRAGMA main.table_info(<table>)`) and use it on both
sides of the `INSERT ... SELECT`, instead of `SELECT *`. This stops any *new* row from being
corrupted on its next migration, and turns a future genuine schema divergence into a loud SQL
error (`no such column`) instead of silent misalignment.

**Repair tool: `clashcontrol/scripts/repair_history_schema_drift.py`** (added 2026-08-14, redesigned
same day after the first two real runs). Detects drift per table by comparing `main`'s and
`history`'s actual on-disk column order, and — only for a table where they actually differ —
builds a correctly-labeled `<table>_repaired` copy (reading every row positionally and
re-inserting it under the right names), verifies it (row counts, a random sample checked for
plausible values), then swaps it in and preserves the original as `<table>_corrupted_backup`
(never dropped). Three explicit stages, each a strictly bigger commitment than the last:
- **(no flags, default) preview** — 100% read-only: schema comparison plus a `SELECT`-only sample
  of what the repair would produce, applied live against the original table via column-alias,
  never creating or writing anything. Verified by a test that checks the history DB file's size
  is byte-for-byte unchanged (not a content hash — `WarHistoryDB.initialize()`'s own
  schema-verification pass legitimately bumps SQLite's internal change counter on every open,
  which is harmless housekeeping unrelated to this script but does mean two genuinely-idle runs
  are never hash-identical; file *size* is the meaningful, bug-catching signal).
- **`--build`** — actually builds `<table>_repaired` for real (the only stage that writes
  substantial data), still never touching the original table's name, then verifies it. Batched
  (`--batch-size`, default 20,000 rows/commit) with a periodic `PRAGMA wal_checkpoint(PASSIVE)`
  (`--checkpoint-every-batches`, default 20) — the same pattern `_migrate_table_batch_by_date`
  already uses, and for the same reason: the first real run against `history.war_attacks` (78.6M
  rows) as one giant unbatched transaction grew the WAL to 6.5GB+ in under 2 minutes with zero
  progress output and had to be killed. Resumable from `MAX(id)` already in `_repaired` if
  interrupted.
- **`--apply`** — builds if not already fully built (instant if it is), verifies, and only if
  verification passes, swaps the repaired tables in (fast, atomic, one transaction) and recreates
  the original named indexes.

`--db`/`--history-db` default to `CONFIG.db_path`/`CONFIG.history_db_path`, the same DEV/PROD
auto-resolution `run_history_migration_now.py`/`run_db_maintenance_now.py` already use. 7 tests in
`tests/unit/test_repair_history_schema_drift.py`, including one using the exact real-world 11-column
`war_summary` drift shape (not just a simplified case) end to end, and one proving resumability
after a simulated interruption.

**Status as of 2026-08-14**: fix shipped and tested; a real `--build` run against DEV's
`history.db` (`war_attacks`: 78.6M rows, `war_summary`: 4.0M rows) was in progress as of this
writing. `--apply` (the actual swap) has **not yet been run against any real `history.db`** (DEV
or PROD) — that's a deliberate, separate, explicitly-authorized step once the build+verification
output has been reviewed. Until then, don't trust any
`history.war_attacks`/`war_summary` column beyond `id`, `war_id`, `clan_tag`, `date` (war_attacks
only — `war_summary.date` IS affected), `player_name`, `player_tag`, `th_level`.

📖 Prevention rule: [AGENTS.md](../../AGENTS.md) Cardinal Rule 1.

### Follow-up: the same bug existed on the READ side too (found + fixed 2026-08-16)

The 2026-08-14 fix above only covered the *write* path — the monthly migration. While
investigating why the "Manage Enrollment" hover pop-up showed a player's Skill Score but not
their Attacks/Missed-Attacks/Attack-Defense-Ratio, the identical bug turned up on the *read*
side: every sync/async method that reads BOTH `main.<table>` and `history.<table>` into one
result set via `WITH x AS (SELECT * FROM main.t UNION ALL SELECT * FROM history.t)` also
matched columns by **position**, not name — so any row actually contributed by `history` (i.e.
any war old enough to have been archived) came back with `max_attacks`/`missed_attacks`/
`defensive_stars`/`map_position`/etc. silently misaligned, for exactly the same reason as the
write-path bug: `history`'s physical column order differs from `main`'s.

Confirmed against DEV's real `data/clashcontrol_history.db`: a raw diagnostic `SELECT * FROM
main.war_attacks UNION ALL SELECT * FROM history.war_attacks` for a real player showed
`max_attacks` holding an opponent tag string for her older (archived) attacks — while a plain
named-column `SELECT max_attacks, ... FROM history.war_attacks` against the same rows showed
correct, sane values. This means the *stored* data itself was NOT corrupted (the 2026-08-14
write-path fix was already doing its job) — only every one of these read queries was
misinterpreting it on the way out.

**Fix**: `WarHistoryDB._explicit_column_list_sync()` (sync counterpart of the existing async
`_explicit_column_list()`) and a public `explicit_column_list_sync()` alias for other modules
that share this class's `sync_conn()`. Every affected query — ~20 call sites across
`clashcontrol/db_manager.py` (both sync and async), `QBhelperfunctions.py` (`/whois` reliability/
activity/skill), and `clashcontrol/QBdiscocmdshelper_admin_command.py` (`/backfill_cwl_groups`) —
now names its columns explicitly on both sides of every `main`/`history` `UNION ALL`, immune to
physical order regardless of which schema a row actually comes from.

A second, still-live **write**-path instance of the original bug was also found and fixed in
the same pass: `WarHistoryDB._bulk_move_chunk()` (the one-time/manual `fast_bulk_history_
migration()` path, invoked via `run_history_migration_now.py --fast` for large catch-up runs)
used a bare `INSERT INTO history.<table> SELECT * FROM main.<table> ...` — never covered by the
2026-08-14 fix, which only touched `_migrate_table_batch_by_date`/`_migrate_cwl_table_by_season`
(the normal monthly-migration path). Fixed the same way.

**Coverage confirmed complete (2026-08-16, second pass)**: after initially leaving 3 manually-
invoked diagnostic/audit scripts unfixed as "lower priority," asked directly whether coverage
was actually 100% — re-audited the whole repo rather than re-asserting confidence. Grepped every
`SELECT *` in the entire codebase (not just the files already touched) and categorized each one;
also checked for positional (non-named) row access as a separate risk category. Result: `clashcontrol/
scripts/analyze_cwl_rounds.py` (9 query blocks), `clashcontrol/scripts/audit_cwl_league_rank.py` (1 —
confirmed it genuinely reads the drifted `state`/`result` columns, not just theoretically
exposed), and `clashcontrol/scripts/harvest_cwl_war_tags.py` (1) all needed the same fix, now applied
via a new shared `explicit_column_list_from_conn()` module-level helper (next to
`attach_history_db`) so standalone scripts share one implementation instead of each copy-pasting
it. `clashcontrol/scripts/backfill_group_track_war_updates.py` and `repromote_mid_season_clans.py`
(the other two scripts touching `history.*`) were directly inspected and confirmed to already
use fully explicit column lists. Confirmed via `PRAGMA table_info`/direct file inspection that
only 4 tables are ever physically present in `history.db` at all — every other `SELECT *`
anywhere in the repo targets a main-only table and is structurally immune to this bug class,
not just unaffected by luck.

**New standing guardrail — `WarHistoryDB.check_hot_history_schema_parity_sync()`**: called once
at bot startup (`ClashControl.py`'s `initialize_database()`, logged at `CRITICAL` if non-empty).
Compares `main.<table>` vs `history.<table>` column **SET** (not order — a pure reorder is now
harmless everywhere, by design, and deliberately not flagged) for all 4 mirrored tables. A
genuine column SET mismatch (one schema got a column the other didn't) is not automatically
recoverable the way a reorder is, so this exists to fail loudly the moment a future migration
introduces one, rather than surfacing as a `no such column` error or a silently-missing stat
months later. Regression-tested in `tests/unit/test_hot_history_schema_parity.py`; the read-path
fix itself is regression-tested in `tests/unit/test_hot_history_read_query_column_alignment.py`
(reproduces the exact real drift shape found on DEV and proves the two most directly-implicated
query functions — `get_player_attack_history_sync`, `get_clan_attack_history_sync` — return
correct values despite it).

📖 Prevention rule: [AGENTS.md](../../AGENTS.md) Cardinal Rule 1 (extend it to cover reads,
not just the migration write path, next time it's edited).

**Verification methodology check (2026-08-16, third pass)**: asked whether limiting the grep to
the literal string `SELECT *` was itself too narrow — a fair challenge, since it leaves two
different gaps unchecked: (a) `SELECT`/`*` split across separate lines, which a plain line-based
grep can't see, and (b) an explicit-column UNION where the two sides' column lists don't
actually match each other (a hand-typo bug with the identical symptom, not a wildcard-drift bug
at all). Checked both directly: a multiline-aware regex search for `SELECT` immediately followed
by `*` (any whitespace/newlines between them) found nothing new; a script parsing every
`SELECT {var} FROM main.T ... UNION ALL SELECT {var} FROM history.T` pattern this round's fixes
introduced (51 instances, across single- and multi-line forms) confirmed 0 mismatches — every
fix reused one Python variable on both sides rather than hand-typing two lists, so a copy-paste
slip wasn't structurally possible for those. The handful of pre-existing hand-written
explicit-column UNIONs that predate this session's fixes (`clan_tag`/`war_id`/
`league_group_id`-only unions in `get_all_war_attacks_existing_sync`,
`get_all_war_summary_keys_sync`, `get_all_war_clan_tags`, `get_global_db_statistics_sync`, and
`_handle_backfill_cwl_groups_inner`) were checked by hand and also match. A final broad,
case-insensitive, `DISTINCT`-aware `SELECT * FROM` scan across every file that even mentions
`history.` turned up nothing beyond the two docstring lines that describe the incident in prose.

### On-demand ops scripts

`clashcontrol/scripts/run_history_migration_now.py` and `clashcontrol/scripts/run_db_maintenance_now.py` let
you trigger the monthly hot→history migration / nightly VACUUM+ANALYZE maintenance immediately
via CLI (bot must be stopped first) instead of waiting for the scheduled window. Both are
idempotent and safe to interrupt/rerun.

---

## Database Schema

### Core Tables (22 total)

**Per-Attack Tables** (Phase 8 - Complete, sole war data store since Phase 9):
- `war_attacks` - Per-attack rows: one row per attack per player per war. UNIQUE(war_id, player_tag, attack_order). Sentinel rows (attack_order=0) record missed-all-attacks players.
- `war_summary` - One row per war per tracked clan: results, stars, destruction, team size, CWL metadata, lineup JSON. UNIQUE(war_id, clan_tag).

**Leaderboard data flow:**

The `get_clan_attack_history_sync()` method in `db_manager.py` aggregates `SUM(stars)`, `COUNT(attacks)`, `SUM(destruction)` per (war_id, player_tag) from `war_attacks`. Legacy data that was previously in the retired `war_history` table was migrated into `war_attacks` during Phase 9 (synthetic rows with `attack_order=1`, `destruction=0.0`).

`_merge_entries()` in `QBhelperfunctions.py` accumulates `Total_Dest_Pct` across wars and computes `Avg_Dest_Pct = Total_Dest_Pct / Attacks` for the `Ø🔥/Atk` leaderboard column.

**cwlinfo data flow:**

`_generate_cwlinfo_archive_embeds()` previously read from `archive/*.json`. It now reads from the `war_summary` table via `get_war_summaries_sync(clan_tag, is_cwl=True)`. Lineup emojis are rendered from the stored `clan_lineup_json` / `opp_lineup_json` columns (JSON arrays of TH levels). The `round_number` column (INTEGER, NULL for regular wars, 1-7 for CWL) was added 2026-05-09 and is populated at finalization time via `cwl_league_rounds` lookup; NULL for wars finalized before the CWL round tracking feature was deployed.

### war_summary: reconstructed legacy rows (WAR_SUMMARY_UNKNOWN = -1)

The bot's first wars (2025-07-26 to 2026-01, 317 wars across 10 clans) were stored only in the old
aggregated `war_history` table (one row per player per war: star total, missed attacks, TH, stars
conceded). The 2026-03-01 migration rebuilt `war_attacks` + `war_summary` only for wars whose raw
JSON still existed (from about 2025-11 on); on 2026-03-07 the remaining `war_history` rows were
copied into `history.war_attacks` as synthetic rows (`attack_order=1` carrying the star total,
`destruction=0`, no defender) and `war_history` was dropped — without `war_summary` rows. No raw
JSON exists for them and the CoC API has no history, so this is all the data there is.

On 2026-09-26 their `war_summary` rows were reconstructed (`backfill_legacy_war_summaries.py`,
one-off, generated on DEV, applied on PROD) with a sentinel for every value that is not available:

| Column | Value in a reconstructed row |
|---|---|
| `opponent_tag` | real — `war_id` is `<OPPTAG>_<YYYYMMDDHHMM>` |
| `team_size`, `attacks_per_member`, `is_cwl`/`war_type`, `cwl_season`, `clan_attacks_used`, `date` | real |
| `opponent_stars` | real (sum of each player's stars conceded; exact in 895/902 checked modern wars) — `-1` for the 9 wars of the bot's first week, when conceded stars weren't recorded |
| `opponent_name` | from `clans` when the opponent is known there (252/317), else `''` |
| `clan_stars` | `-1` — per-player star totals can't be deduplicated per base (exact in ~5 % of regular wars) |
| `clan_destruction`, `opp_destruction`, `opp_attacks_used` | `-1` — never stored |
| `result` | `''` (the existing "no result" convention), `state` = `war_ended` |

**`-1` = `WAR_SUMMARY_UNKNOWN` (`clashcontrol/constants.py`) means "data not available", never a
number.** Real values are always `>= 0`. Readers must:
- exclude it from SQL aggregates: `SUM(CASE WHEN col >= 0 THEN col ELSE 0 END)`, never a bare
  `SUM(col)` (enforced repo-wide by `tests/unit/test_war_summary_unknown.py`);
- show it as `?` (`_fmt_ws_stars()` / `_fmt_ws_destruction()` in `QBhelperfunctions.py`);
- never derive a result from it (`classify_war_result()` returns `❔ Unknown`).

`-1` rather than `0` so a reader that forgets the rule shows an obviously wrong value instead of a
plausible zero; rather than `NULL` because the columns are `NOT NULL` and relaxing that would mean
rebuilding `war_summary` in both DBs (Cardinal Rule 1). `/whois clan` reports these wars as
"without result".

**Maindata** (Phase 3 - Complete):
- `clans` - Clan metadata and subscription tracking. Key columns: `has_active_subscriptions`, `track_war_updates`, `war_league`, `is_deleted` (BOOLEAN DEFAULT 0 — set when the clan no longer exists in the CoC API; cleared automatically on any successful `GET /clans/{tag}` response).
- `clan_families` - Family definitions
- `clan_family_members` - Junction: families ↔ clans
- `users` - User accounts with notification settings
- `user_players` - Junction: users ↔ player accounts
  CWL preference columns (`cwl_permanent_optout`, `cwl_permanent_optin`, `cwl_permanent_bench`,
  `cwl_optout_send_dm_anyway`, `cwl_default_preferred_league_rank`) are listed once in
  `db_manager.USER_PLAYER_CWL_PREF_COLUMNS`. That list is what `get_user()` loads and what
  `_replace_user_players_rows()` preserves across its DELETE+re-INSERT; a column missing from it
  is silently reset by every `save_user()` (2026-09-22 bug: opt-in and send-DM-anyway were).
  These columns are owned by the DB — `set_cwl_preferences_sync()` writes them directly, so the
  save keeps the existing row's values and uses the CACHE dict only for a tag new under that
  discord_id. Guarded by `tests/unit/test_user_players_cwl_prefs_roundtrip.py`.

  **The UNASSIGNED pool is written row by row** (tracker #0166). `discord_id = 'UNASSIGNED'`
  holds every unlinked player the bot has seen (thousands of rows), so it never goes through
  `save_user()`'s full DELETE+re-INSERT. Changed or added pool players go through
  `CACHE.persist_players()` → `upsert_user_players()` (`ON CONFLICT(discord_id, player_tag) DO
  UPDATE` of name, verified, TH, clan and primary flag; CWL preferences, `id` and `added_at` of an
  existing row stay). A player removed from the in-memory pool list needs
  `CACHE.remove_persisted_players()` → `delete_user_players()`, because nothing else drops the row.
  When moving a player between owners, write the new owner first, so a failure in between leaves
  the tag under both owners (reads and the startup cleanup resolve that), never under none.
  `coc_role` is memory-only (no column): it is refreshed by the clan fetch and is `None` after a
  restart until then, and a role-only change is not persisted. Checks: `[POOL-WRITE]` per cycle
  (`full` must stay 0) and the nightly `[POOL-DRIFT]` memory-vs-DB comparison.
- `user_buddies` - Per-user "Save-your-Buddy" links: stores a user's buddy player tags
  so buddy war reminders / notifications can be delivered.
- `guild_config` - Discord server configuration
  Key columns: language, role IDs (newbie/member/coc roles), registration config,
  war notification config, welcome message config:
  `welcome_message_enabled` (BOOLEAN DEFAULT 0), `welcome_message_mode` (TEXT DEFAULT 'clan_link'),
  `welcome_apply_channel_id` (TEXT), `welcome_clan_tag` (TEXT, legacy single-clan column —
  superseded by `guild_welcome_clans`/`guild_welcome_families` below; kept as a read-only
  fallback in `get_guild_config()` for guilds not yet re-saved under the new multi-select UI),
  `cwl_coordinator_role_id` (TEXT, tracker #0086 — an **existing** guild role the admin links to
  CWL coordinator status. The bot never creates or deletes it, unlike the `coc_role_*` family;
  `guild_role_manager.sync_cwl_coordinator_role()` only reconciles its membership against the
  union of `cwl_clan_coordinators` across every clan. NULL = not linked = never synced),
  `cwl_coordinator_role_mode` (TEXT DEFAULT 'single', tracker #0092 — `'single'` uses
  `cwl_coordinator_role_id`; `'per_clan'` uses `cwl_clan_coordinator_roles` below instead)
- `cwl_clan_coordinator_roles` - Per-clan linked CWL coordinator role (tracker #0092):
  `(guild_id, clan_tag, role_id)`, UNIQUE(guild_id, clan_tag), FK guild_config ON DELETE CASCADE.
  Only active while `cwl_coordinator_role_mode = 'per_clan'`; kept across mode switches so
  switching back restores the links. Written replace-all by `save_cwl_clan_coordinator_roles()`,
  loaded into the guild config dict as `cwl_clan_coordinator_roles: {clan_tag: role_id}`.
- `guild_member_families` - Junction: guilds ↔ families
- `guild_member_clans` - Junction: guilds ↔ clans
- `guild_guest_clans` - Junction: guilds ↔ clans they invited as CWL guests (2026-09-22), with
  `first_invited_season`/`last_invited_season`. One row per (guild, clan) — a clan invited by
  several guilds has several rows. Written by `handle_post_clan_config` (web_bridge.py) on every
  clan-config save; removed only via /clan management → Families → "Remove Guest Clan", which
  refuses while the clan is on an upcoming or still-running season. Grants the member role (not
  CoC in-game roles) and counts as tracked for `has_active_subscriptions`, but is NOT part of the
  guild's CWL family (`resolve_guild_member_clan_tags()` excludes it). No FK — listed in
  `CLAN_TAG_REFERENCING_TABLES` instead. Seeded once from existing seasons (bot_metadata key
  `guild_guest_clans_backfill_v1`). Mirrored in `CACHE.guild_guest_clans`.
- `guild_setup_dismissed` - /setup steps a guild marked "we don't use this" (tracker #0151,
  2026-10-11): `guild_id`, `step_id` (a `config_audit.STEPS` id), `dismissed_at`;
  `UNIQUE(guild_id, step_id)`, undo deletes the row. No user column on purpose (no personal
  data). Config only: hot DB, no history mirror, no FK. Mirrored in `CACHE.guild_setup_dismissed`
  (guild_id -> {step_id}), written through `CACHE.set_setup_step_dismissed()`.
- `guild_absences` - Guilds with stored data the bot is no longer in (tracker #0154, 2026-10-13):
  `guild_id` (PK), `guild_name`, `absent_since` (UTC ISO). Written by `on_guild_remove` and the
  startup reconciliation (`INSERT OR IGNORE` — the clock never restarts), deleted on re-join. The
  nightly maintenance (Step 0.9, `guild_presence.purge_expired_absent_guilds()`) deletes a guild's
  data 30 days after `absent_since`: CWL seasons (shared-clan guard first), subscriptions and their
  tracked leaderboard messages, families it owns that no other guild uses, then
  `purge_guild_rows_sync()` (`guild_config` + its FK cascade, guest clans, /setup dismissals,
  guild-scoped `bot_settings`, this row). Users, war data and tracker items are kept. Hot DB only.
  Mirrored in `CACHE.guild_absences`.
- `user_tutorial_progress` - Where a user is in /tutorial (tracker #0121, 2026-10-11):
  `discord_id`, `track` ('user'), `step_id`, `done_steps` (comma list), `updated_at`;
  PK (discord_id, track). Personal data (listed in the privacy policy). No FK to `users` — a
  member can start the tutorial before linking — so `delete_user()` deletes the row explicitly.
  Hot DB only. Mirrored in `CACHE.tutorial_progress`, written through
  `CACHE.set_tutorial_progress()`.
- `guild_welcome_families` - Junction: guilds ↔ families selected (as a whole) for the welcome
  message's clan-link mode. Independent from `guild_member_families` (member-role granting).
- `guild_welcome_clans` - Junction: guilds ↔ individually-selected clans for the welcome
  message's clan-link mode. A clan and its owning family are mutually exclusive per guild
  (enforced by `WelcomeMessageConfigView`, not by a DB constraint) — different families are
  independent of each other.
- `guild_clan_roles` - Per-clan Discord role IDs scoped to a guild (one role id per
  clan_tag within a guild_id); backs per-clan role assignment.
- `guild_clan_custodians` - Per-clan war-notification custodians scoped to a guild (multiple
  discord_user_id rows per clan_tag within a guild_id, up to 5, selected via `/clan management`
  → notifications mode); their IDs are @mentioned in the channel war notification for that clan.
- `subscriptions` - Channel subscriptions for updates
- `leaderboard_messages` - Discord message tracking for updates

**Notification State** (Phase 6 - Complete):
- `notification_state` - Player DM notification tracking (prevent duplicates)
- `channel_notification_state` - Channel notification tracking (prevent duplicates)

**Cross-Restart State**:
- `bot_metadata` - Key-value store for state that must survive bot restarts
  (e.g. one-time migration markers, last-run timestamps).
- `bot_testers` - Bot-wide (not per-guild) allowlist of Discord user IDs for DM-testing gates.

**Bug/Feature Tracker** ([BUG_FEATURE_TRACKER_PLAN.md](../../plans/implemented/BUG_FEATURE_TRACKER_PLAN.md), Phases 1-7 — 2026-08-20; full item
lifecycle, bridge, and MCP server, see the dedicated [BUG_FEATURE_TRACKER.md](BUG_FEATURE_TRACKER.md) doc):
- `bot_settings` - Bot-wide key/value settings, composite `PRIMARY KEY (guild_id, key)` with
  `guild_id = ''` meaning global (the only scope wired up today). Distinct from `bot_metadata`
  above: this table is for admin-configurable settings (e.g. tracker channel IDs), not
  internal cross-restart bookkeeping.
- `tracker_items` - One row per filed bug/feature report. `item_number` (AUTOINCREMENT) is a
  single shared `#NNNN` pool across both `item_type` values ('bug'/'feature'). Hot-only, no
  `history` mirror (Rule 1 parity does not apply; Rule 14 named-column access still does).
- `tracker_attachments` - Junction: tracker items ↔ uploaded files, `ON DELETE CASCADE`.
  `local_path` is the on-disk copy under `CONFIG.tracker_data_dir` (agent-readable, no expiring
  CDN URL); `discord_url` is the bot's own re-upload, not the reporter's original attachment URL.
- `tracker_testcases` - Junction: tracker items ↔ manual test-case rows, `ON DELETE CASCADE`.
  `seq` orders rows within one `(item_number, environment)` pair.
- `tracker_items.test_channel_id` / `test_message_id` (added via `_add_column_if_missing` inside
  `_create_tracker_schema()` itself, Phase 5) - pointer to the posted `#cc-testing` message.
- `tracker_items.priority` / `tracker_testcases.priority` (added via `_add_column_if_missing`,
  2026-08-22) - `TEXT NOT NULL DEFAULT 'MEDIUM'`, one of HIGH/MEDIUM/LOW. Item priority is set by
  the reporter in the `/bug`/`/feature` modal (a `discord.ui.RadioGroup`, not a dropdown — see
  [CODE_STRUCTURE.md](CODE_STRUCTURE.md) § Radio Groups Inside Modals); test-case priority is set per row by whoever
  calls `tracker_add_testcases`/`set_tracker_testcases()` (no Discord modal composes test cases,
  see [BUG_FEATURE_TRACKER.md](BUG_FEATURE_TRACKER.md)) and defaults to MEDIUM when omitted.

**CWL Round Tracking** (2026-05-09 - Complete):
- `cwl_league_groups` - One row per (clan × season) capturing which group each clan belongs to.
  PK: (cwl_season, clan_tag). Index on league_group_id so any clan can find its 7 group-mates.
  Columns added 2026-05-10: `league_rank` (e.g. "Master League II"), `cwl_ended` (0/1),
  `group_rank` (1-8), `total_stars` (with 10-star win bonus), `total_destruction` (sum of
  clan_destruction × team_size across all ended wars).
- `cwl_league_rounds` - One row per CWL war: maps war_tag → (cwl_season, cwl_round 1-7, league_group_id).
  PK: war_tag (globally unique). Joined to war_summary via war_tag to populate round_number.
  Populated by CacheManager._process_league_group_response() on every fresh get_league_group() call.

**Search Index** (2026-05-15 - Complete; extended 2026-08-17 - see [CWL_PROD_PERFORMANCE_FIX_PLAN.md](../../plans/implemented/CWL_PROD_PERFORMANCE_FIX_PLAN.md)
Steps 9 & 11):
- `player_name_index` - Fast name-lookup index: one row per unique player_tag with their most
  recent known name and `last_seen` ISO timestamp. ~6.6 M rows on production (per the
  2026-08-16 PROD incident log analysis, [CWL_PROD_PERFORMANCE_FIX_PLAN.md](../../plans/implemented/CWL_PROD_PERFORMANCE_FIX_PLAN.md) — supersedes the
  2026-07-26 ~6.2M figure above, which itself superseded an earlier stale ~125K estimate found
  in two docstrings and corrected the same day).
  Populated/maintained by `_upsert_player_name_index_in_conn()` inside every war write path
  (INSERT OR IGNORE ... ON CONFLICT DO UPDATE WHERE excluded.last_seen > stored).
  Also updated by `update_player_name_index_sync()` when coc_cache detects a live API name change.
  Sentinel rows (attack_order=0) ARE included so missed-war players appear in /whois searches.
  **No longer loaded into memory** (2026-08-18, [PLAYER_NAME_INDEX_RETIREMENT_PLAN.md](../../plans/implemented/PLAYER_NAME_INDEX_RETIREMENT_PLAN.md) Steps 5-6 —
  `CACHE.player_name_index`, the in-memory `Dict[str, Tuple[str, str]]` mirror and its O(n)
  Python-side search, is retired; this table now exists purely as the write-through source that
  keeps `player_name_search`/`player_name_fts` below in sync). See the 2026-08-18 dated entry
  further down for the full retirement writeup.
- `player_name_search(player_tag PK, name, name_lower)` / `player_name_fts` (FTS5, trigram
  tokenizer) — 2026-08-17, Step 11, **unconditional since 2026-08-18** (the
  `CONFIG.cwl_use_fts_player_search` rollout flag and the in-memory fallback it gated were both
  retired once DEV+PROD burn-in confirmed parity — see below). `player_name_search` is a plain
  table (PK-indexed, backs the CWL guest search's `#` tag-PREFIX mode — `player_tag LIKE
  ?||'%'`); `player_name_fts` is FTS5 with the trigram tokenizer (backs actual name-SUBSTRING
  search) — feasibility confirmed live via SSH on both DEV (SQLite 3.50.4) and PROD (SQLite
  3.45.2), both fully support FTS5 + trigram. Kept in sync by the SAME two writers as
  `player_name_index` above (`_upsert_player_name_index_in_conn` / `update_player_name_index_
  sync`), re-reading the just-upserted `player_name_index` row rather than trusting the write
  batch's own value directly, so a WHERE-guarded "not newer, skip" outcome there can never leave
  these two tables holding a stale name `player_name_index` itself rejected. One-time idempotent
  backfill on every startup (`_backfill_player_name_search_if_needed()`), guarded by a row-count
  comparison against `player_name_index` so it's a no-op once already in sync. `/whois`'s own
  search (`QBdiscordcmds.py`) uses a different, two-step design — see the 2026-08-18 dated entry
  further down — rather than calling `search_player_names_sync` directly, since it needs
  guild-member completeness a plain `LIMIT`-based query can't guarantee on its own.
  **FTS5 is a property of the interpreter's SQLite, not of this repo (2026-12-06).** The
  bot uses the SQLite bundled with whatever Python runs it, and a Python/package update can
  silently change that: on 2026-12-05 the PROD NAS's Python package moved to a build with SQLite
  3.54.1 compiled WITHOUT FTS3/4/5 (the previous one, 3.45.2, had it). Startup still passed —
  `CREATE VIRTUAL TABLE IF NOT EXISTS player_name_fts` is a no-op once the table exists — and the
  first write to it, inside the war-write batch transactions, raised `no such module: fts5` and
  rolled the whole batch back (orphaned-CWL finalization and the Phase-3 flush failed every 5
  minutes; deferred file moves piled up). Now: `probe_fts5_trigram()` runs at schema creation (a real
  throwaway FTS5 trigram table) and logs CRITICAL when it fails; `WarHistoryDB._fts5_available`
  then switches `player_name_fts` off — writers keep `player_name_search` current and skip the
  FTS tables, name search (`_search_player_names_fts_sync`, i.e. `/whois` and CWL guest search)
  falls back to an `instr(name_lower, ?)` scan over `player_name_search` (same case-insensitive
  substring result, no index, slow on millions of rows). A runtime `no such module` caught by a
  writer/search flips the same flag. While FTS5 is missing the metadata marker
  `player_name_fts_rowid_scheme` is set to `PLAYER_NAME_FTS_STALE_VALUE`, so the first startup on
  an FTS5-capable Python rebuilds `player_name_fts` from `player_name_index`. To check a
  Python: `python -c "import sqlite3;print(sqlite3.connect(':memory:').execute('select
  sqlite_compileoption_used(\"ENABLE_FTS5\")').fetchone())"` must print `(1,)`. Tests:
  `tests/unit/test_fts5_unavailable_fallback.py`.
  **The fix for the PROD NAS: `pysqlite3-binary` (2026-12-06).** `clashcontrol/sqlite_compat.py`
  `use_fts5_capable_sqlite()` runs at the very top of `ClashControl.py` (before anything imports
  `sqlite3`/`aiosqlite`) and, only when the stdlib SQLite fails the FTS5 probe and `pysqlite3` is
  installed and passes it, puts `pysqlite3` into `sys.modules['sqlite3']` (+ `sqlite3.dbapi2`), so
  aiosqlite and every `import sqlite3` use it. DEV (stdlib has FTS5) is untouched; a missing
  pysqlite3 just leaves the degraded fallback above. `requirements.txt` carries it with a
  `linux`/`x86_64` marker (the only wheel PyPI has). The startup log has a `SQLite:` line naming
  what is in use. Verified on the NAS: `pysqlite3_binary-0.5.4.post2-cp314-cp314-manylinux2014_x86_64`
  = SQLite 3.51.1, FTS5 on. Rollout: `pip install -r requirements.txt` in the bot's venv, restart,
  check the `SQLite:` line says `pysqlite3 (... FTS5 ok)`; the stale FTS table is rebuilt on that
  first start (`[DB-SCHEMA] Backfilling ... rowid scheme migration`, a few minutes on PROD's rows,
  off the event loop). Tests: `tests/unit/test_sqlite_compat.py`.
  **DEV and PROD run different SQLite versions on purpose** (2026-12-06): DEV uses the Windows Python's
  stdlib SQLite, PROD uses the pinned `pysqlite3-binary` wheel (3.51.1) — no prebuilt package gives one
  version on both (pysqlite3-binary has no Windows wheel; sqlean.py has no matching Linux one). Compatibility
  is kept by a floor, not by identity: `sqlite_compat.MIN_SQLITE_VERSION` (3.35.0, because of `RETURNING`;
  raise it when a newer SQL feature is added) is checked at startup (`[SQLITE-VERSION]` CRITICAL log), the
  FTS5 probe covers the one compile-time option we depend on, and the pysqlite3 pin keeps PROD's version from
  drifting on a plain `pip install -U`. The `SQLite:` startup line shows the version in use on either side.
  - **2026-08-17 follow-up fix — `player_name_fts` rowid**: `player_tag` is declared `UNINDEXED`
    in the FTS5 schema, which only excludes it from full-text `MATCH` — it does NOT give SQLite
    any index for a plain equality lookup, so `DELETE FROM player_name_fts WHERE player_tag = ?`
    (the incremental writer's original pattern) falls back to a full table scan. That was
    invisible in tests but stalled every PROD update cycle right after the startup backfill
    populated the table to its real ~6.6M rows — one flush batch's worth of changed players
    turned into hundreds of full scans back to back. Fixed by giving `player_name_fts` an
    explicit `rowid` — the one column FTS5 genuinely indexes — mirrored from
    `player_name_search`'s own SQLite-assigned rowid (looked up, never computed): one bulk
    `SELECT ... rowid FROM player_name_search` for the backfill, one small chunked lookup for the
    incremental writer. Stable across repeated upserts since `ON CONFLICT DO UPDATE` never
    changes a row's rowid. A `bot_metadata` marker (`player_name_fts_rowid_scheme` =
    `player_name_search_rowid_v2`) forces one full rebuild of any table populated under an older
    scheme, since the row-count guard alone can't detect a stale rowid scheme.
    - **v1 → v2**: the first version of this fix (`tag_hash_v1`) derived the rowid from a
      per-tag `hashlib.blake2b()` call instead, specifically to avoid the DB round-trip above.
      That was the wrong trade-off: measured at 355.25s for ~6.6M rows on DEV (fast hardware),
      and PROD's much weaker CPU never finished it at all — it hit `ClashControl.py`'s 30-minute DB-init
      safety timeout and failed to start. v2's lookup approach measured 82.42s for the same
      dataset on the same DEV hardware (4.3x faster), since it replaces 6.6M individual Python
      hash calls with a single bulk SQL query.
  - **2026-08-18 — `/whois` migrated too, via a two-step search, not a bigger cap**
    ([PLAYER_NAME_INDEX_RETIREMENT_PLAN.md](../../plans/implemented/PLAYER_NAME_INDEX_RETIREMENT_PLAN.md) Steps 1-3): the note above ("out of this step's
    scope") is now out of date. A naive migration — just pointing `/whois` at a higher-`LIMIT`
    FTS5 reader — would have reintroduced the exact same completeness problem one order of
    magnitude later (a guild member sorting past a 5000-match global cap, instead of past 25).
    Fixed instead with a two-step design: `QBdiscordcmds._build_guild_player_name_matches()`
    does an always-complete, uncapped Python substring match over the guild's OWN player pool
    (built fresh from the same 3 in-memory CACHE sources the old post-search reorder step used —
    `user_accounts`, `temp_war_stats`, `coc_clan_cache` — small enough, a few hundred entries at
    most, to run directly on the event loop with no threading needed), and only THEN does
    `db_manager.search_player_names_full_sync()` (new, `hard_cap=5000`, shares its FTS5 MATCH
    core with `search_player_names_sync` via `_search_player_names_fts_sync`) fill in the
    "everyone else" fallback, deduplicated by tag. Guild matches are structurally first in the
    concatenation, so they can never be pushed out by the `[:25]` UX slice regardless of how
    many unrelated global matches exist — the ordering guarantee is positional, not a sort key.
    Replaces the old separate `tag_to_clan`-based reorder step entirely (redundant once the
    guild pass already produces that same split by construction). New i18n key
    `commands.whois.player_search_too_short` — the 3-character FTS5 trigram floor only gates
    the global fallback, not the guild pass, which has none.
  - **2026-08-18 — `CACHE.player_name_index` (the in-memory dict) and
    `CONFIG.cwl_use_fts_player_search` (the rollout flag) both retired**
    ([PLAYER_NAME_INDEX_RETIREMENT_PLAN.md](../../plans/implemented/PLAYER_NAME_INDEX_RETIREMENT_PLAN.md) Steps 5-6), once the Step 4 DEV/PROD checkpoint and
    live PROD guest-search burn-in both confirmed the SQL path fully replaces the in-memory
    scan. `CACHE.search_player_names()` now unconditionally delegates to
    `db_manager.search_player_names_sync()`, with no fallback branch — the flag's `False` branch
    and its in-memory implementation are both gone, not just disabled. Removed:
    `CACHE.player_name_index` itself, `load_player_name_index()`/`_load_player_name_index_sync()`
    (the startup loader), `set_player_name()` (the writer — `coc_cache.py`'s
    `update_player_info_in_user_accounts()` keeps its `update_player_name_index_sync()` DB
    write-through, just drops the now-pointless in-memory mirror call alongside it),
    `_player_name_tuple()` and `SEARCH_PLAYER_NAMES_MAX_COLLECT` (both now-unused helpers),
    `web_bridge.py`'s in-memory fallback branch in the guest search's `#` tag mode, and
    `cwl_use_fts_player_search` from `config.py`/`.env` entirely. One residual behavior change:
    `QBdiscordcmds._build_guild_player_name_matches()`'s source-2-only fallback (a tag known only
    via `temp_war_stats`, with no name from `user_accounts`/`coc_clan_cache`) used to resolve a
    display name via `CACHE.player_name_index`; with that gone, such a tag is now silently
    skipped rather than adding a DB round-trip (and the `asyncio.to_thread()` wrapping it would
    require) to what's meant to stay a fast, in-memory-only, event-loop-safe pass — accepted as a
    narrow edge case (e.g. a player who left their clan mid-war). `player_name_index` the TABLE
    is untouched and still the write-through source of truth for `player_name_search`/
    `player_name_fts` above — only the in-memory `CACHE` mirror and its own O(n) scan are gone.

### Foreign Key Relationships

**Key constraints:**
- `user_players.discord_id` → `users.discord_id` ON DELETE CASCADE
- `user_players.current_clan_tag` → `clans.clan_tag` ON DELETE SET NULL
- `clan_family_members.family_tag` → `clan_families.family_tag` ON DELETE CASCADE
- `clan_family_members.clan_tag` → `clans.clan_tag` ON DELETE CASCADE
- `guild_member_families.guild_id` → `guild_config.guild_id` ON DELETE CASCADE
- `guild_member_families.family_tag` → `clan_families.family_tag` ON DELETE CASCADE
- `guild_member_clans.guild_id` → `guild_config.guild_id` ON DELETE CASCADE
- `guild_member_clans.clan_tag` → `clans.clan_tag` ON DELETE CASCADE
- `guild_clan_custodians.guild_id` → `guild_config.guild_id` ON DELETE CASCADE
- `notification_state.discord_id` → `users.discord_id` ON DELETE CASCADE

**Intentional exceptions:**
- `subscriptions.clan_tag` has **no FK constraint** because it can store both clan tags and family tags.
- `leaderboard_messages.clan_tag` is not FK-constrained (nullable and used as metadata).

**Data integrity:**
- Orphaned records automatically deleted when parent removed
- Referential integrity enforced at database level
- Validation helper: `_ensure_clan_exists()` syncs cache → database before FK inserts

---

## Snapshot tables never store ownership (2026-08-22)

**Rule: a snapshot table may record what *happened* — who we DMed, what they answered — but never
who *currently owns* an account. `user_players` is the single authority for ownership, and every
reader resolves it live.**

Three CWL tables are enrollment/season-time snapshots: `cwl_signups`,
`cwl_shared_clan_players`, `cwl_player_season_status`. Each carried a `discord_id` column copied
out of `user_players` at write time and never refreshed. Because the name said "ownership",
readers trusted it as ownership — so an account linked *after* Start Enrollment ran rendered grey
("Not Linked") on the board forever, and an account re-linked to a different Discord user kept
routing enrollment DMs to the previous owner. See [COPILOT_PITFALLS_COOKBOOK.md](COPILOT_PITFALLS_COOKBOOK.md) Pitfall 37 for
the full incident.

The column is now **`dmed_discord_id`** on all three tables, which is the one fact it legitimately
holds. It was renamed rather than dropped for two reasons: it is the only place the value exists
for a never-linked guest tag added via search, and "who did we actually DM" is a real audit fact.

`idx_cwl_signups_discord` was **dropped**, not renamed — nothing ever filtered `cwl_signups` by
that column, so it was pure write cost on every signup insert.

Deliberately **not** renamed, because there the column really does mean ownership or an actor:
`users.discord_id`, `user_players.discord_id`, `notification_state.discord_id`,
`cwl_events.created_by_discord_id`, and the bridge's `discord_user_id` request parameters.

The Discord Activity's board payload still exposes the key **`discord_id`** — that field is now
resolved live from `user_players` on every read, so it genuinely *is* ownership and the name is
correct there. Only the DB columns changed; no frontend change or redeploy was needed.

Migration: `_rename_column_if_present()` (`db_manager.py`), the companion to
`_add_column_if_missing()` — PRAGMA-guarded, idempotent, and a no-op on a fresh DB. If both the
old and new names somehow exist (a half-applied migration) it logs a warning and leaves the table
alone rather than guessing which column holds the real data.

## Clan Capital raid tables (tracker #0115, 2026-09-22)

Two **main-only** tables. They are deliberately NOT in `_HOT_HISTORY_MIRRORED_TABLES` and the
monthly hot->history migration never touches them (~50K rows/year), so Cardinal Rule 1's UNION
rules never apply. Every read queries `main` directly.

- `capital_raid_seasons` — PK `(clan_tag, season_start)`. `season_start`/`season_end` are ISO UTC
  keys (`2026-09-18T07:00:00Z`, always a Friday 07:00), identical across clans. `state`:
  `pending` (roster snapshotted, API not serving the season yet) / `ongoing` / `ended` (API values)
  / `no_result` (window closed and the API never delivered it — also the marker the one-time
  first-run backfill writes for a clan that didn't raid last weekend, so it isn't polled again). `finalized = 1` once `ended` or
  `no_result`; a finalized row is frozen. `roster_snapshot_at` records when the eligibility
  snapshot was taken (>30 min after start is flagged in the output).
- `capital_raid_members` — PK `(clan_tag, season_start, player_tag)`. One row per **eligible**
  player (on the roster at season start, the in-game rule) plus attackers. `attacks = 0` means
  "not attacked yet" while `ongoing`, "missed" once `ended`, and is ignored for `pending`/`no_result`.
  Zero rows are written ONLY by the one-time start snapshot (`snapshot_capital_raid_roster`),
  never by the per-cycle upsert, so later joiners can't become eligible. Zero rows of players who
  left the clan are deleted each cycle; attacker rows are always kept.
- Settings columns (same change): `users.raid_reminders_enabled` (default 0),
  `raid_hours_before_end` (24), `raid_reminder_scope` ('not_attacked');
  `guild_config.channel_raid_notifications_enabled` (0), `raid_notification_threshold_hours` (24),
  `raid_notification_scope` ('not_attacked'), `raid_notification_channel_id` (NULL = use
  `war_notification_channel_id`). Separate columns because `users.notification_type` has a CHECK
  constraint that can't be widened in place.

Design: [tracker-0115-capital-raid-leaderboards.md](../../plans/implemented/tracker-0115-capital-raid-leaderboards.md)

## Migration Principles

### 1. Idempotent Operations
**All database writes must be re-runnable:**

```sql
-- Safe to run multiple times (no duplicates)
INSERT OR IGNORE INTO war_attacks (...) VALUES (...);
INSERT OR REPLACE INTO clans (...) VALUES (...);

-- Safe schema changes
CREATE TABLE IF NOT EXISTS war_attacks (...);
CREATE INDEX IF NOT EXISTS idx_war_attacks_war_id ON war_attacks(war_id);
```

**Benefits:**
- Migration scripts can be re-run to fix data issues
- Prevents duplicate records
- Safe recovery from partial failures

### 2. Validation After Migration
**Always validate data integrity:**

```python
# Validation checks
- Record count: JSON count == DB count
- Relationship integrity: No orphaned foreign keys
- Data ranges: Stars, attacks, TH levels in valid ranges
- Format validation: Tags start with #, dates in ISO format
```

### 3. Fail-Fast Behavior
**Database errors terminate bot startup:**

```python
# ClashControl.py initialization
try:
    CACHE.db_manager = WarHistoryDB()
    await CACHE.db_manager.initialize(CONFIG.db_path)
except Exception as e:
    logging.error(f"Database initialization failed: {e}")
    raise RuntimeError("Bot cannot start without database")
```

### 4. Essential-Field Bypass for New Columns
**When a new column is added via `ALTER TABLE`, existing cache entries will have `NULL`/missing values for it.**

ClashControl's `fetch_clan_war_data()` (in `QBhelperfunctions.py`) has an essential-field bypass:
if a required field is absent in the `clan_name_cache` entry, it forces an immediate API fetch
even though the TTL gate would otherwise suppress it. This populates the field without waiting
up to 12 h for the next scheduled refresh.

```python
# QBhelperfunctions.py — fetch_clan_war_data()
_ESSENTIAL_CLAN_FIELDS = ('war_league',)
```

**Rule: every time you add a new column to the `clans` table that is required at runtime,
also add the field name to `_ESSENTIAL_CLAN_FIELDS`.** That is the only code change needed
— the bypass will automatically trigger a backfill fetch for any clan missing it.

Example: if you add a `home_league` column:
```python
_ESSENTIAL_CLAN_FIELDS = ('war_league', 'home_league')  # add here
```

**Exception — `is_deleted`**: This column does NOT belong in `_ESSENTIAL_CLAN_FIELDS`.
It is managed entirely by the clan-deletion detection system (see below) and defaults
to `False` for pre-migration rows, which is the correct safe default.

**Why:**
- Data corruption is unacceptable
- Prevents silent failures
- Forces immediate attention to database issues

### 4b. Clan Deletion Detection (`is_deleted`)

When Supercell permanently deletes a clan, the CoC API returns `404 NotFound` on every
subsequent `GET /clans/{tag}` call. Without special handling this generates hundreds of
`[ERROR]` log lines per day (one per polling cycle).

**How the system works** (all implemented 2026-05-31):

| Step | Where | What happens |
|---|---|---|
| Detection via `get_clan` | `QBhelperfunctions.py` `fetch_clan_war_data()` | `coc.NotFound` from `CACHE.coc_clan_cache.get_clan()` → `_mark_clan_deleted()` called; function returns `None` |
| Detection via `get_current_war` | `QBhelperfunctions.py` `fetch_clan_war_data()` | `coc.NotFound` from `get_current_war_from_api()` and `get_clan` TTL gate was active → verify via `get_clan`; if also `NotFound` → `_mark_clan_deleted()` |
| Mark deleted | `QBhelperfunctions.py` `_mark_clan_deleted()` | Sets `clan_name_cache[tag]["is_deleted"] = True` and calls `persist_clan()` to write to DB; logs one `[CLAN-DELETED]` warning |
| Skip in polling loop | `ClashControl.py` Phase-1 build | After the `track_war_updates` skip, any clan with `is_deleted=True` is also skipped; no API calls, no errors |
| Auto-restore | `clashcontrol/coc_cache.py` `_update_clan_metadata()` | Any successful `GET /clans/{tag}` response for a clan where `is_deleted=True` → clears to `False` + logs `[CLAN-RESTORED]` + persists |
| DB persistence | `clashcontrol/cache_manager.py` `persist_clan()` | Passes `is_deleted` from cache dict to `save_clan()` |
| DB schema | `clashcontrol/db_manager.py` | `is_deleted BOOLEAN NOT NULL DEFAULT 0`, baked directly into the base `CREATE TABLE IF NOT EXISTS clans` statement (no separate `ALTER TABLE` migration — `db_manager.py` has none currently; see Hot/History DB Split above) |

**Migration safety**: `get_all_clans_dict()` maps a `NULL` value to `False`, so any legacy row
predating this column is never incorrectly skipped.

(See the `_ESSENTIAL_CLAN_FIELDS` exception note above — `is_deleted` intentionally does not
belong there, since it's managed by this deletion-detection system instead.)

---

### 5. Connection Recovery
**Automatic reconnection for transient failures:**

- `_ensure_connection()` validates connection before every DB operation
- `_reconnect()` closes stale connection and opens fresh one with all pragmas
- Replaces 34 manual `if not self.conn: raise` guards with centralized check
- Explicit `BEGIN`/`ROLLBACK` transactions on 6 compound write methods:
  `save_user()`, `save_guild_config()`, `save_subscriptions_for_channel()`,
  `save_all_subscriptions()`, `save_clan_family()`, `delete_notification_state_for_war()`

### 6. Persistent Thread-Local Sync Connections
**Eliminate per-call connect/close overhead for Phase-3 sync writes:**

- `_get_sync_conn()` caches a `sqlite3.Connection` in `threading.local()` storage
- Opened once per thread, reused for all subsequent sync writes (never closed per-call)
- All pragmas applied via `_apply_sync_pragmas()` on first open (WAL, synchronous=NORMAL,
  busy_timeout=5000, foreign_keys=ON, temp_store=MEMORY, cache_size=-65536 for 64 MB page cache)
- Eliminates ~1,500+ connect/close cycles per Phase-3 run on server-machine/HDD
- `sync_batch()` context manager uses persistent connection; only manages `_batch_deferred` flag

### 7. Retry-on-Locked for User-Facing Async Writes
**Ensure Discord UI interactions survive concurrent finalization bursts:**

- `_retry_on_locked(coro_factory)` — async retry helper with exponential backoff
  (0.5 → 1.0 → 2.0 → 4.0 s, 4 retries, ~7.5 s total before giving up)
- Catches `sqlite3.OperationalError` containing "database is locked"
- Re-creates the coroutine on each attempt (consumed coroutines cannot be re-awaited)
- Wrapped methods (user-facing, must never fail):
  `save_user()`, `save_guild_config()`, `save_subscriptions_for_channel()`, `save_clan_family()`,
  `save_leaderboard_message()`, `delete_leaderboard_message()`
- Each wraps an `_impl` method that holds `_write_lock` with `finally: release()` + `rollback()`,
  so retries always get a clean connection state
- Not wrapped (periodic/background — tolerate transient failure):
  `save_all_subscriptions()`, `delete_notification_state_for_war()`

### 8. Batched War DB Writes (P0 + P1)
**Reduce hundreds of individual commits to a handful of batched transactions:**

- `war_write_batch(batch_size=50)` — context manager that activates batch collection
  on the current thread. While active, `add_war_data_sync()` and `update_war_data_sync()`
  append data to thread-local lists instead of writing immediately.
- On context exit: `_flush_pending_war_writes()` executes all collected data in batched
  transactions (50 wars per COMMIT). Each batch:
  1. `PRAGMA wal_autocheckpoint=0` (suppress random I/O mid-burst)
  2. `BEGIN` → `executemany` all attacks + summaries → `COMMIT`
  3. Restore auto-checkpoint
  4. After all batches: `PRAGMA wal_checkpoint(PASSIVE)`
- `defer_file_move(src, dst)` — defers `os.replace()` when batch active; immediate otherwise.
  Ensures archive file moves happen AFTER DB writes succeed (consistency).
- `activate_war_batch_on_thread(appends, updates, file_moves)` — sets batch state on the
  current worker thread, pointing to shared lists. Used by Phase-3 `asyncio.to_thread()`.
- Two integration points:
  1. Orphan finalization: single thread + `war_write_batch()` wrapping all `manage_war_files()`
  2. Phase-3 loop: per-clan `asyncio.to_thread()` with `activate_war_batch_on_thread()`,
     then `flush_pending_war_writes()` after the loop

---

## Database-Only Mode (Current State)

### No Feature Flags
**All data storage is database-backed:**
- No `USE_DB_FOR_*` environment variables
- No conditional logic for JSON fallbacks
- Single code path: database always

### Data Flow
```
Discord Event
    ↓
ClashControl.py (commands)
    ↓
cache_manager.py (business logic)
    ↓
db_manager.py (database operations)
    ↓
SQLite database (data/clashcontrol.db)
```

### Cache Manager Responsibilities
- **NEVER** directly access database
- ALL database operations via `CACHE.db_manager.*`
- Maintains in-memory cache for performance
- Handles save/load coordination

### Database Manager Responsibilities  
- Runtime code: **ONLY** module that imports `aiosqlite` / `sqlite3`
- ALL SQL queries contained here
- Connection management (WAL mode, pragmas)
- Error handling and logging
- Synchronous wrappers for Discord.py event loop compatibility

**Note:** Some one-off maintenance scripts under `clashcontrol/scripts/` may import `sqlite3` directly for offline validation/repair.

---

## Backup & Recovery

### Backup Strategy
```bash
# Daily automated backup via nightly VACUUM INTO (prod server-machine — runs automatically)
# DB lives at: ${PROD_DATA_DIR}/data/clashcontrol.db  (eSATA SSD)
# Since the hot/history DB split, back up BOTH files:
#   ${PROD_DATA_DIR}/data/clashcontrol.db          (hot: current + previous month)
#   ${PROD_DATA_DIR}/data/clashcontrol_history.db  (history: everything older)

# Manual backup before a risky change (run on server-machine shell)
cp ${PROD_DATA_DIR}/data/clashcontrol.db \
  ${PROD_BOT_ROOT}/backups/qapbot_$(date +%Y%m%d_%H%M%S).db
cp ${PROD_DATA_DIR}/data/clashcontrol_history.db \
  ${PROD_BOT_ROOT}/backups/qapbot_history_$(date +%Y%m%d_%H%M%S).db
```

> ⚠️ **Production data is accessible from Windows at `${PROD_SSD_UNC}`.**
> **NEVER access this path without explicit user confirmation — it is the live production database.**

```powershell
# Dev: manual backup
Copy-Item "data\clashcontrol.db" "data\clashcontrol_backup_$(Get-Date -Format 'yyyyMMdd_HHmmss').db"
```

### Database Integrity Check
```powershell
# Verify database health
sqlite3 "data\clashcontrol.db" "PRAGMA integrity_check;"

# Should return: ok
```

### Recovery From Corruption
```powershell
# 1. Stop bot
# 2. Check integrity
sqlite3 "data\clashcontrol.db" "PRAGMA integrity_check;"

# 3. If corrupted, restore from backup
Remove-Item "data\clashcontrol.db" -Force
Copy-Item "data\clashcontrol_backup_YYYYMMDD_HHMMSS.db" "data\clashcontrol.db"

# 4. Restart bot
```

---

## Performance Characteristics

### Query Performance
- **War history lookup**: <10ms for single clan/month
- **Leaderboard generation**: <50ms for 50-player clan
- **Full history scan**: figures below are stale (dated from when the DB held ~47K records,
  vs. millions today — see Database Size); not re-benchmarked at current scale, don't rely on
  the old <500ms figure

### Database Size

**⏱ Time-sensitive figures — verified 2026-07-26, not code-change-triggered.** Unlike most of
this doc (kept current via the "update docs in the same change" rule — see Cardinal Rule 15 in
[AGENTS.md](../../AGENTS.md)), these numbers grow purely with usage over time, with no
single code change to hang an update on. The previous version of this section (~98K attack
rows, ~500 KB maindata) was many months stale before this refresh. Don't treat the numbers
below as current without re-checking if it's been a while — re-verify directly against
`data/clashcontrol.db` + `data/clashcontrol_history.db` (see query pattern in git history / ask for a
re-check) rather than trusting them long-term.

- **Hot DB** (`data/clashcontrol.db`): ~21.9 GB — `war_attacks` 65.1 M rows, `war_summary` 3.0 M rows,
  `clans` ~399 K rows, `player_name_index` ~6.2 M rows, `cwl_league_groups` ~524 K rows,
  `cwl_league_rounds` ~1.83 M rows
- **History DB** (`data/clashcontrol_history.db`): ~16.4 GB — `war_attacks` 48.3 M rows, `war_summary`
  2.36 M rows, `cwl_league_groups` ~262 K rows, `cwl_league_rounds` ~440 K rows
- **Combined**: ~38.3 GB total, ~113.4 M `war_attacks` rows, ~5.34 M `war_summary` rows
- **Maindata** (`users`/`user_players`/config tables): tiny by comparison — low hundreds of rows

### Optimization
- Indexes on all lookup columns (clan_tag, player_tag, war_id, date)
- Composite indexes: `war_attacks(clan_tag, date)`,
  plus a UNIQUE(war_id, player_tag, attack_order) index (serves `war_id` lookups; the former
  `idx_wa_war_clan(war_id, clan_tag)` was dropped in Build 214); `war_summary` has a
  UNIQUE(war_id, clan_tag) index, `war_summary(clan_tag, date)` and `war_summary(clan_tag, cwl_season)`
- `war_id` lookups / the `war_attacks.war_id = war_summary.war_id` JOIN are served by the UNIQUE
  constraints' automatic indexes (`sqlite_autoindex_war_summary_1` = (war_id, clan_tag)). The separate
  `idx_ws_war_id` (added 2026-03-08) and `idx_wa_war_clan` were redundant and are dropped once at STARTUP
  (`WarHistoryDB._drop_superseded_indexes`, `SUPERSEDED_INDEXES`, Build 214 — deliberately not in unattended
  nightly maintenance; a failure is logged and skipped; ~27 s on a 40 GB PROD copy, query plans unchanged,
  war finalization ~9 % faster). Do not re-add them.
- WAL mode for concurrent read performance
- Synchronous=NORMAL (faster writes, acceptable risk on server-machine)

### Query Anti-Patterns to Avoid
- **Full-table-scan subquery as LEFT JOIN target**: using a derived table like
  `SELECT player_tag, MAX(th_level) FROM war_attacks GROUP BY player_tag` as a LEFT JOIN
  materializes the entire `war_attacks` table for every call (~500ms each). Use column
  fallbacks (`COALESCE(NULLIF(wa.defender_th, 0), wa.th_level)`) instead.
- **Missing index on JOIN target**: always verify that the right-hand side of a JOIN has
  an index on the join column; SQLite will silently full-scan the target table otherwise.
- **Never `LEFT JOIN` a `UNION ALL` CTE** (e.g. `ws AS (SELECT * FROM main.war_summary UNION ALL
  SELECT * FROM history.war_summary)` joined via `FROM wa LEFT JOIN ws ON ...`): SQLite cannot use
  a co-routine for the right-hand side of a LEFT JOIN, so it MATERIALIZEs the compound subquery in
  full BEFORE the join — scanning every row of both underlying tables (multi-million rows on prod)
  on every call, regardless of how selective the outer query is. This caused `/whois player` to
  take 59s+ (and OOM under load) after the 2026-07-11 hot/history split introduced the pattern.
  Confirm via `EXPLAIN QUERY PLAN` ("MATERIALIZE ws" + "SCAN main.X"/"SCAN history.X"). Fix:
  `LEFT JOIN` each physical table directly (`LEFT JOIN main.war_summary ws_h ... LEFT JOIN
  history.war_summary ws_a ...`) and `COALESCE(ws_h.col, ws_a.col, ...)` the columns — each table
  keeps its own index usable for a cheap per-row SEARCH instead of a full scan (verified: 59s →
  0.02s on the same DB). `INNER JOIN`s and scalar subqueries against a `UNION ALL` CTE do **not**
  have this problem — only `LEFT JOIN` triggers forced materialization. Fixed functions
  (2026-07-16): `get_player_war_history_sync`, `get_player_attack_summary_sync`,
  `get_player_monthly_star_dist_sync`. Check `EXPLAIN QUERY PLAN` for "MATERIALIZE" before
  shipping any NEW query joining hot+history data.
- **Ambiguous column name after splitting one UNION-ALL CTE into two direct joins**: when
  rewriting `LEFT JOIN ws` (single CTE) into `LEFT JOIN main.X ws_h ... LEFT JOIN history.X ws_a`
  (the fix above), watch for any `GROUP BY`/`ORDER BY` that reuses a column name which is a REAL
  column on the underlying table (e.g. `is_cwl`, `cwl_season`). With one merged CTE only one
  source exposed that column name, so SQLite resolved it unambiguously. With two separately
  joined tables BOTH now expose it, so a bare `GROUP BY is_cwl` becomes genuinely ambiguous even
  though the SELECT list defines an `is_cwl` alias via `COALESCE`. Fix: `GROUP BY`/`ORDER BY` the
  full expression (`COALESCE(ws_h.is_cwl, ws_a.is_cwl, ...)`), not the bare alias. Bit
  `get_player_monthly_star_dist_sync` and `compute_roster_stats_sync` after the 2026-07-16 fix —
  check every `GROUP BY`/`ORDER BY`, not just the SELECT list, when doing this kind of rewrite.
- **`COUNT(*)`/`COUNT(DISTINCT)` over hot+history has no O(1) shortcut**: `wars_count`/
  `attacks_count` in `get_global_db_statistics_sync()` require a full index scan across BOTH hot
  and history `war_summary`/`war_attacks` (5M+ and 94M+ rows) — SQLite cannot know these counts
  without scanning, even across a `UNION ALL` of two attached schemas. Direct cause of `/status`
  being slow (~3s fast local SSD, 20+s prod NAS). Since it's a reporting stat with no
  business-logic dependency, fixed with a TTL cache on the `WarHistoryDB` instance
  (`_global_stats_cache` / `_GLOBAL_STATS_TTL`, raised to 25h on 2026-08-03) rather than
  incremental counters (which would require touching every insert/delete site — much higher risk
  for a cosmetic stat). 2026-08-18: the 20+s cost itself was found live on PROD to matter even
  with the cache, because the fire-and-forget startup warm-up call shared `WarHistoryDB`'s
  8-connection sync pool with the periodic clan-fetch cycle's Phase-1 (also starting at bot
  startup), starving it for the scan's whole duration. Two independent fixes, both in
  `get_global_db_statistics_sync()`: (1) the 5 sub-queries now run concurrently instead of
  sequentially on one connection, cutting wall time to roughly the slowest single query; (2) every
  exact computation persists its result to `bot_metadata` (JSON, with a wall-clock
  `computed_at_utc`), and the plain startup warm-up (`ClashControl._warm_global_db_stats_cache()`,
  `force_refresh=False`) now restores that snapshot via `preload_global_db_statistics_from_
  snapshot()` — a single tiny row read — instead of ever re-running the scan cold on a restart.
  Only a brand-new DB with no snapshot yet, or an explicit `force_refresh=True` (nightly
  maintenance / manual `/status` refresh), still pays the real (now-parallelized) scan cost.

---

## Nightly maintenance (current behaviour)

`nightly_db_maintenance()` runs on a dedicated connection with Discord commands blocked
(`db_maintenance_mode`), after the hot→history migration and purge steps of
`run_nightly_maintenance_routine()` (`ClashControl.py`):

1. **WAL checkpoint** (TRUNCATE), unqualified so it covers the attached `history` DB too.
2. **VACUUM** of `main` when the free list exceeds the proportional threshold (or a page-size
   migration is pending). Otherwise **REINDEX only when `QBcore.db_reindex_requested` is set**,
   i.e. after SQLite reported corruption (tracker #0155). SQLite B-trees do not degrade from
   churn; a routine REINDEX cost ~1,900 s a night for nothing.
3. **ANALYZE** of every table except `ANALYZE_SKIP_TABLES` (`war_attacks`, `war_summary`), then
   `PRAGMA optimize`. SQLite ≥ 3.46 reads every index of a table to count rows, which took
   ~16 min on PROD (Build 215). Never put an unqualified `ANALYZE` back. The skipped tables'
   statistics age: `log_war_stats_staleness()` logs `[DB-MAINT] War-table statistics OK/stale`
   every night and warns at `WAR_STATS_STALE_RATIO` (1.5x); then run a cold ANALYZE of those two
   tables on its own connection. Re-measure ANALYZE cold after any SQLite version change.
   ANALYZE runs with `PRAGMA analysis_limit=1000`, so an index whose rows all share one value
   (the partial `idx_wa_zero_attacks`) is recorded as ~1,000 rows per value whatever its size.
   Lookups on `war_attacks` therefore write `+attack_order = 0`, and only the COUNT in
   `get_global_db_statistics_sync()` uses that index (Pitfall 84).

The hot→history migration is rolling: `main` keeps about `CONFIG.history_retention_days` (75)
days, and each night moves the next days due within a time budget (`_history_cutoff()`). A CWL
week day (3rd-8th of a month) holds ~2.1M `war_attacks` rows against ~1M on other days, so the
nights that move them (~75 days later) take ~40 min on PROD instead of ~10-15.

**No update cycle runs during the routine.** `run_nightly_maintenance_routine()` holds the cycle
gate (`QBcore.db_maintenance_idle_event`) for its whole run. Running the migration alongside
cycles (Build 235) failed on PROD on 2026-12-20: the migration hit "database is locked", and the
DB step closed the connection under the tail of a cycle, which ended `periodic_main()` (plan
[tracker-0164 §15](../../plans/tracker-0164-update-cycle-profile.md)). Related rules:

- **Migration transactions are `BEGIN IMMEDIATE`** (write lock before the first read), so a
  competing writer makes them wait instead of failing with `SQLITE_BUSY_SNAPSHOT`. Batches are
  `_MIGRATION_BATCH_ROWS` (20,000, ~20 s on PROD), with boundaries from one sorted pass per day
  and table; a per-batch `ORDER BY id ... OFFSET` probe would sort the whole remaining day.
- **"The routine is running" is `QBcore.nightly_routine_idle_event`**, held for the whole
  routine. `do_maintenance_shutdown()` waits for it, so no shutdown path closes the DB
  mid-migration, and /admin Execute Nightly Maintenance refuses a second run while it is held.
- **`periodic_main()` survives any exception** from a cycle or from the code after it (logged,
  back-off, next cycle); before, anything but a `RuntimeError` ended the cycle loop silently.

How each of these came about (incidents, measurements, superseded designs):
[clashcontrol/docs/history/DATABASE_ARCHITECTURE_HISTORY.md](history/DATABASE_ARCHITECTURE_HISTORY.md).

---

## Not planned: temp war stats and archives in the DB
**Not currently planned:**
- Phase 4: Temp war stats (JSON → DB)
- Phase 5: War archives (JSON → DB)

**Reason**: Current JSON-based approach works well for temporary/archive data. Database migration adds complexity with minimal benefit.

---

## Troubleshooting

### Bot won't start: "Database not initialized"
- Check database file exists: `Test-Path "data\clashcontrol.db"`
- Check file permissions (read/write)
- Review startup logs for specific error

### "Foreign key constraint failed"
- Indicates orphaned record (referencing non-existent parent)
- Use `/admin integrity` command for database consistency checks
- Or restore from backup

### "Database is locked"
- Common during heavy Phase-3 finalization: sync threads hold WAL writer lock
  during rapid sequential writes; async connection's busy_timeout may be exceeded
- Defense layers (in order):
  1. `PRAGMA busy_timeout=5000` on all connections (wait up to 5s for lock release)
  2. `synchronous=NORMAL` on sync connections (sub-ms commits, lock held briefly)
  3. `deferred_commit=False` in `sync_batch()` (WAL lock released between writes)
  4. `_retry_on_locked()` on user-facing async methods (exponential backoff 0.5→4s)
- If still occurring: check for zombie sqlite3 sessions or external DB browsers
- Restart terminal/IDE if needed

### Slow queries
- Run: `sqlite3 "data\clashcontrol.db" "PRAGMA optimize;"`
- Check indexes exist: `.schema` in sqlite3
- Review query patterns in logs

### Database corruption
- Stop bot immediately
- Run integrity check
- Restore from most recent backup
- Review server-machine stability (if on network storage)

### `VACUUM INTO` swap: Windows vs Linux file-handle semantics
`nightly_db_maintenance()`'s VACUUM path does `VACUUM INTO 'x.vacuumed'` then swaps it into place
with `os.remove(-wal/-shm)` + `os.replace()`. Closing the sqlite3 connection AFTER this swap works
on Linux (unlink/rename on an open file just detaches the directory entry) but fails on Windows
with WinError 5/32 (can't delete/rename a file with an open handle). Fix: close the connection
FIRST, then remove/replace, then reopen. Bit DEV testing on Windows; PROD (Linux) was unaffected,
but the ordering is now correct on both.

### Random pre-existing index corruption — always run a quick_check after big DB ops
After a migration+VACUUM on the DEV DB (2026-07-12), `PRAGMA integrity_check` found
"wrong # of entries in index sqlite_autoindex_clans_1" — not caused by the migration itself
(confirmed: no actual duplicate `clan_tag` rows; `COUNT(*)` was correct, only
`COUNT(DISTINCT clan_tag)` was inflated by stale index entries). Fixed instantly with
`REINDEX clans`. Run `PRAGMA integrity_check`/`quick_check` after any big VACUUM/migration op on a
DB whose provenance includes raw file copies (vs. proper backup/restore tooling) — cheap
insurance, and `REINDEX` is a safe, non-destructive fix for this class of issue.

---

## References

**Code:**
- Database manager: `clashcontrol/db_manager.py`
- Cache manager: `clashcontrol/cache_manager.py`
- Consistency check: `/admin integrity` command (replaces deprecated check_database_consistency.py)
- On-demand nightly maintenance runner (still present): `clashcontrol/scripts/run_db_maintenance_now.py`
- Maindata migration (completed, script deleted): migrate_maindata_to_db.py
- Maindata migration validation (completed, script deleted): validate_maindata_migration.py
- war_history migration (completed 2026-03-08, script deleted): migrate_war_history_to_war_attacks.py
- war_attacks backfill migration (completed 2026-03-08, script deleted): backfill_map_positions.py
- player_name_index backfill (completed, script deleted): backfill_player_name_index.py
- CWL league-group v2 migration (completed, script deleted): migrate_cwl_league_groups_v2.py

**Documentation:**
- Architecture: [clashcontrol/docs/CODE_STRUCTURE.md](CODE_STRUCTURE.md)
- History of schema and maintenance decisions: [clashcontrol/docs/history/DATABASE_ARCHITECTURE_HISTORY.md](history/DATABASE_ARCHITECTURE_HISTORY.md)
