# PostgreSQL migration lessons (benchmark notes)

General findings from the SQLite-vs-PostgreSQL benchmark of the war pipeline and player-name search (no infrastructure details;
the environment-specific notes are kept out of the repo). Apply these if the bot ever moves to PostgreSQL.

- **Collation:** declare text key columns (tags, war_ids, dates stored as text) `COLLATE "C"`. SQLite compares BINARY; a locale collation made
  index builds ~2.5x slower and inserts ~40 % slower.
- **Prefix lookups:** `LIKE 'x%'` needs an index with `text_pattern_ops` (or a "C" column). With psycopg, auto-prepared statements (after 5
  executions) use a generic plan that cannot use it: set `prepare_threshold=None` on those connections. (SQLite: `LIKE` is case-insensitive and
  cannot use the index; use `GLOB 'x*'` or a range query.)
- **DDL while the bot runs:** SQLite blocks all writers for the whole `CREATE INDEX` / `REINDEX` / `ANALYZE` / big `DELETE` / `VACUUM`;
  PostgreSQL's `CREATE INDEX CONCURRENTLY` / `REINDEX ... CONCURRENTLY` / `VACUUM` / `DELETE` do not block writers.
- **After a bulk load:** `VACUUM (FREEZE, ANALYZE)` before measuring or going live (hint bits, autovacuum noise).
- **Redundant indexes:** a UNIQUE(war_id, ...) already serves `war_id =` lookups; `idx_wa_war_clan(war_id, clan_tag)` and `idx_ws_war_id` cost
  7-16 % write throughput in both engines.
- **Do not bother with:** unnest/COPY batching, batch size, synchronous_commit, wal_compression, checkpoint tweaks (no measurable effect);
  monthly partitioning (-27 % writes, needs `date` in every PK/UNIQUE) unless retention becomes a problem.
- **Benchmark hygiene:** compare warm numbers (cold first reads looked like 1.4 s spikes), take medians of >= 3 runs, give both engines the
  same maintenance memory, set SQLITE_TMPDIR (never let index sorts land in a small tmpfs), and never `ALTER SYSTEM RESET` a setting a profile owns.
