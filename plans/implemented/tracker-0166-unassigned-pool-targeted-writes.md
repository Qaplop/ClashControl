# Tracker #0166 — Stop rewriting the whole UNASSIGNED pool for single-player changes

Status: **implemented in Build 226** (2026-12-13, Opus 5.5), see section 7. Deploy it only after
Build 218 (#0163, UNASSIGNED-scan fix in the same function) has been validated on PROD (its #0163 test
case: NON-GC stalls >= 1 s near 0 after 6 h), as its own build so the two changes stay attributable.
Priority context: performance priority 2 (update-cycle speed incl. DB writes). It does not block the event
loop (the write runs in the aiosqlite thread), but it holds the SQLite write lock and rewrites ~8.3k rows.

---

## 1. Facts (verified in code and data, 2026-12-13)

### 1.1 What a pool save does

`CACHE.persist_user("UNASSIGNED")` -> `db_manager.save_user()` -> `_save_user_impl()`:

1. `_sync_write_fence` (to_thread), then `_write_lock`.
2. `_ensure_clans_exist(<current_clan_tag of every pool player>)` — 2 queries over ~8k tags.
3. `BEGIN`; UPSERT the `users` row for `UNASSIGNED`.
4. `_replace_user_players_rows()`: SELECT the CWL-pref columns of all pool rows; `DELETE FROM user_players
   WHERE discord_id='UNASSIGNED'`; Python de-dup of the in-memory list; `executemany` INSERT of every row.
5. DELETE + re-insert `user_buddies` (none for UNASSIGNED); `COMMIT`. FK failure -> retry with all
   `current_clan_tag = NULL`.

Size: `user_players` 8,647 rows, **8,295 UNASSIGNED**, 178 distinct owners (local copy of the PROD DB
dated 2026-12-12 09:07, read-only). The 2026-09 code comments say 5,794 -> +43 % in three months; the
pool only grows.

Cost of steps 4-5 alone, measured on DEV (NVMe, user_players only, no FK checks): **38-46 ms per full
rewrite vs 1.9 ms for a single-row upsert**. PROD (server-machine CPU + NAS storage) is several times slower, and
each rewrite holds the single SQLite write lock that war finalisation also needs.

Side effects of the delete + re-insert today: every pool row gets a new `id` (AUTOINCREMENT grows by ~8.3k
per save) and a new `added_at` (column default `datetime('now')`; the INSERT doesn't list it). `get_user()`
orders by `is_primary DESC, added_at`, so ordering then falls back to insertion order. The same reset
happens to a registered user's rows on every `persist_user(uid)` (pre-existing, harmless for 1-5 rows;
noted only so nobody relies on `added_at` meaning "linked at").

### 1.2 Who triggers it

Update cycle (the frequent one):
* `coc_cache._update_player_info_in_user_accounts_locked()` runs after every fetch of a tracked clan
  (`has_active_subscriptions`). Tracked clans have a 280 s soft TTL, so **every tracked clan, every
  ~5-minute cycle**. It persists `"UNASSIGNED"` when any UNASSIGNED player of that clan
  * changed TH / clan / name / **coc_role** (`_apply_member_field_updates`),
  * departed (`current_clan_tag -> None`), or
  * is new (`new_tags` -> appended to the pool).

Command paths (rare, user-triggered), all in `clashcontrol/QBdiscocmdshelper.py`:
* `~1257-1272` link/restore inside the registration flow: removes the tag from the pool list, then
  `persist_user(account_tag)` + `persist_user("UNASSIGNED")`; deletes the pool user if it became empty.
* `unlink_player()` `~2470-2523`: appends the player to the pool, persists the user + pool.
* `unlink_all_players()` `~2526-2572`: same for all of a user's players.
* `restore_player_from_unassigned()` `~2680-2755`: removes from the pool, persists both.

Checked and NOT pool writers: `cache_manager.update_player_info...` at ~2146 (skips UNASSIGNED),
`guild_role_manager` (skips), `config_audit`, `web_bridge` (read-only), ClashPerk import
(`ui_clan_management.py:7588` persists the changed user ids `apply_import_changes` returns — confirm in
implementation that it never returns `"UNASSIGNED"`; the startup cleanup in `db_manager` ~2235 removes
UNASSIGNED rows whose tag also has a real owner), API-token override
(`~1086`, previous owner is a real user).

### 1.3 The biggest trigger: `coc_role` is memory-only

`user_players` has **no `coc_role` column**; `_replace_user_players_rows` doesn't write it and `get_user()`
doesn't read it. Consequences:

1. A pure in-game promotion/demotion of an UNASSIGNED player triggers a full pool rewrite that changes
   **nothing** in the DB.
2. **After every restart** `coc_role` is `None` for every loaded player. The first fetch of each tracked
   clan sees `None -> "member"/"elder"/...` for every tracked member, so (nearly) **every tracked clan with
   an UNASSIGNED member triggers one full pool rewrite in the first cycle after startup** — up to ~197
   rewrites (the pool has members in 197 clans) in the first few cycles. Registered users get the same
   treatment, but their lists are small.

### 1.4 Concurrency today

`CoCClanCache._update_locks` serialises `update_player_info_in_user_accounts` per **clan tag** only
(Pitfall 35, 2026-08-21). Two different clans can mutate the shared pool list and call
`persist_user("UNASSIGNED")` concurrently; `_write_lock` serialises the DB writes and each writes the full
current list, so the last writer wins *with everyone's mutations*. Row-level writes remove that coupling:
each caller writes only its own rows.

---

## 2. Design

Principle: **the DB write mirrors exactly the in-memory change**, per row, keyed by
`UNIQUE(discord_id, player_tag)`. The full-replace `save_user()` stays for registered users (small lists)
and as a fallback; the pool stops using it.

### 2.1 New db_manager methods (async, same `_write_lock`/fence/retry discipline as `save_user`)

```python
async def upsert_user_players(self, discord_id: str, players: List[Dict[str, Any]]) -> None
async def delete_user_players(self, discord_id: str, player_tags: List[str]) -> None
```

* `upsert_user_players`: `_ensure_users_row(discord_id)` (the UNASSIGNED `users` row must exist; create it
  with the same values `_upsert_users_row` would), `_ensure_clans_exist(<clan tags of THESE players>)`,
  then one transaction with `INSERT ... ON CONFLICT(discord_id, player_tag) DO UPDATE SET
  player_name, verified, th_level, current_clan_tag, is_primary` — **never** the CWL-pref columns on
  conflict (DB-owned, see the 2026-09-22 comment in `_replace_user_players_rows`); on insert take the CWL
  prefs from the dict (same rule as today for "new under this owner"). Leave `added_at` to its default on
  insert and untouched on update.
  FK recovery: same as `_save_user_impl` — on a FOREIGN KEY error retry once with `current_clan_tag=NULL`
  for these players.
  De-dup the incoming list by tag (first wins) like `_replace_user_players_rows`.
* `delete_user_players`: `DELETE FROM user_players WHERE discord_id=? AND player_tag IN (...)`, chunked
  (`_chunked_in_query_sync` pattern, <= 900 params).
* Both wrapped by `_retry_on_locked`, like `save_user`.

CacheManager wrappers (write-through, CACHE is the API — Cardinal Rule on DB access):

```python
async def persist_players(self, discord_id: str, players: List[Dict[str, Any]]) -> None
async def remove_persisted_players(self, discord_id: str, player_tags: List[str]) -> None
```

with the same `users_loaded` guard as `persist_user`.

### 2.2 Update cycle (`_update_player_info_in_user_accounts_locked`)

* Split `_apply_member_field_updates()`'s return into **`db_changed`** (TH, clan, name) and
  **`mem_changed`** (coc_role). Only `db_changed` makes a player dirty for persistence; a role-only
  change stays in memory (role sync reads memory, so behaviour is unchanged). This alone removes the
  restart storm (1.3) for registered users and the pool.
* Collect dirty **player dicts** per owner instead of `affected_user_ids`:
  `dirty: Dict[str, List[dict]]` (member updates with `db_changed`, departures, new pool entries).
* Persist: for `"UNASSIGNED"` -> `persist_players("UNASSIGNED", dirty["UNASSIGNED"])`; for real users keep
  `persist_user(uid)` (small lists, keeps today's semantics including buddies) — or use
  `persist_players` for them too; decide in implementation, but keep the change minimal: pool only.

### 2.3 Command paths

| Site | Today | New |
|---|---|---|
| registration restore (~1257) | remove from list + full pool rewrite (or delete pool user if empty) | `remove_persisted_players("UNASSIGNED", [tag])`; keep the empty-pool `delete_user_account` branch |
| `unlink_player` | append to pool + full rewrite | `persist_players("UNASSIGNED", [player])` |
| `unlink_all_players` | append N + full rewrite | `persist_players("UNASSIGNED", moved_players)` |
| `restore_player_from_unassigned` | remove + full rewrite | `remove_persisted_players("UNASSIGNED", [tag])` |

Order matters for the "move" paths: write the **new owner first, then remove from the old one** (today's
order: `persist_user(account_tag)` before the pool). A crash in between leaves the tag under both owners,
which reads already resolve (verified-wins / UNASSIGNED-last tiebreak) and the startup cleanup removes —
the safe direction. Never the reverse (a crash would lose the account).

### 2.4 Invariant to protect: nothing else relies on "pool rows not in memory get deleted"

Today a full rewrite silently deletes any pool row that is in the DB but not in the in-memory list. After
the change such rows survive. Section 1.2 lists every in-memory removal from the pool list; each gets an
explicit `remove_persisted_players`. A future code path that removes from the pool list without it cannot
be caught by a unit test, so add a **nightly consistency check** (log-only, cheap): in the nightly
maintenance routine, compare the DB's UNASSIGNED tag set with the in-memory one and log `[POOL-DRIFT]
db_only=N mem_only=M` (WARNING if either is non-zero, with up to 5 sample tags). That catches a missed
path on PROD without changing data.

---

## 3. Steps

0. **Measure in the same build, not before it.** Field-only pool changes are not logged today, so the
   rewrite rate can't be read from the current log. Add a counter to the 300 s `[LOOP-LAG]`-style summary:
   `[POOL-WRITE] last 300s: full=N targeted=M rows=R avg_ms=X`. Implement it first, run it once on DEV
   against the old code path to see `full>0` in a restart cycle, then do the fix. On PROD the success
   signal is `full=0` with `targeted` matching real changes, and no write burst after a restart.
1. db_manager: `upsert_user_players`, `delete_user_players` (+ `_ensure_users_row` if needed).
2. cache_manager: `persist_players`, `remove_persisted_players`.
3. coc_cache: `db_changed`/`mem_changed` split; per-owner dirty lists; pool via `persist_players`.
4. QBdiscocmdshelper: the four command sites (table 2.3).
5. Counter + `[POOL-DRIFT]` nightly check (2.4).
6. Tests (section 4), changelog, `BOT_BUILD` bump, doc note in [clashcontrol/docs/DATABASE_ARCHITECTURE.md](../../clashcontrol/docs/DATABASE_ARCHITECTURE.md)
   (its `user_players` section) about the pool's row-level write rule and that
   `coc_role` is memory-only.
7. Manual test case on the tracker item before marking implemented. Owner deploys.

---

## 4. Tests

Unit/integration against a temp SQLite DB (existing fixtures in `tests/integration/test_db_manager.py`):

* `upsert_user_players`: one changed player -> only that row's values change; all other pool rows keep
  their `id` and `added_at` (proves no rewrite); CWL prefs of the changed row are preserved when the row
  exists, taken from the dict when it is new.
* FK recovery: unknown `current_clan_tag` -> row stored with NULL clan, no exception.
* Duplicate tag in the input list -> first wins, no IntegrityError.
* `delete_user_players`: chunking over 900 tags; other owners' rows with the same tag untouched.
* coc_cache: role-only change -> no persist call at all; TH change of a pool player ->
  `persist_players("UNASSIGNED", [that player])`, not `persist_user("UNASSIGNED")`; departure and new
  member -> exactly those dicts; registered user path unchanged.
* Command paths: unlink / unlink-all / restore (both variants) end with the same `user_players` state as
  before the change (run the same scenario through old expectations), and the pool's other rows keep
  their ids.
* Concurrency: two clans updating the pool concurrently (gather of two
  `update_player_info_in_user_accounts`) -> both changes persisted, no IntegrityError.
* Existing tests that assert `persist_user.assert_awaited_once_with("UNASSIGNED")`
  (`tests/unit/test_coc_cache_coverage.py`) change to the new call — update them deliberately, not by
  loosening.

Run `.\run_tests.ps1 -Changed` while iterating, full `.\run_tests.ps1` before commit.

---

## 5. Rollout and validation

* DEV: run a few cycles; check `[POOL-WRITE]` counters and that `/link`, `/unlink`, restore work.
* PROD (owner deploys): first cycle after restart should show **no** burst of pool writes (the restart
  storm is gone); steady state `full=0`; `[POOL-DRIFT]` silent after the first nightly run.
* Rollback: the change is code-only, no schema change; reverting the build restores full rewrites, which
  also repairs any drift (they rewrite from memory).

## 6. Out of scope (separate decision if wanted)

* Persisting `coc_role` as a column (would let role sync assign CoC roles right after a restart before the
  first fetch). Needs a schema migration (Cardinal Rule on migrations); not needed for this ticket.
* Pruning the pool (players who left all tracked clans long ago). It keeps growing; a retention rule is a
  product decision.
* The same delete + re-insert for registered users (`added_at`/`id` churn) — harmless at their size.

## 7. As implemented (Build 226)

* As designed in sections 2-3, with these differences:
  * `upsert_user_players(discord_id, display_name, players)` takes the display name for the case
    where the `users` row has to be created (`INSERT ... ON CONFLICT DO NOTHING`, an existing row is
    never touched). `get_user_player_tags_sync()` was added for the drift check.
  * Step 0 (measuring the old path on DEV first) was not run: the bot is started by the owner, not
    by an agent. The per-write cost comes from section 1.1's DEV measurement; the counter ships with
    the fix and is logged once per cycle as `[POOL-WRITE] since last cycle: full=N targeted=M rows=R
    time=Xms` (after `[CYCLE-CLEANUP]`), not in a 300 s window.
  * Registered users keep `persist_user()` (2.2's "pool only").
  * `unlink_player` / `unlink_all_players` now write the pool (new owner) before the user; before,
    the user's row was removed first. Both restore paths write the new owner first and delete the
    emptied pool only after that.
* `[POOL-DRIFT]` runs in the nightly maintenance's GC block, after `[HEAP-CENSUS]`.
* Tests: `tests/integration/test_db_user_players_targeted.py` (row-level proof via id/added_at,
  CWL prefs, FK recovery, chunked delete), `tests/unit/test_unassigned_pool_writes.py` (role-only
  change not persisted, one targeted write per clan, counters, drift check, write order), and the
  existing coc_cache / unlink tests now assert the targeted calls.
* PROD validation: see the tracker test cases.

