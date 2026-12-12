# PostgreSQL migration lessons (benchmark notes)

General findings from the SQLite-vs-PostgreSQL benchmark of the war pipeline and player-name search (no infrastructure details;
the environment-specific notes are kept out of the repo). Apply these if the bot ever moves to PostgreSQL.

**Decision (2026-12-12): stay on SQLite.** The benchmark was run twice: on a fast desktop (DEV) and on the real production host, a small
2-core NAS-class machine with an SSD and about 10 GB RAM shared with the bot. Only the production-class run decides; see "Results on
production-class hardware" below.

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

## Results on production-class hardware (2 cores, ~10 GB RAM shared with the bot, SSD) - 91 M-row war_attacks, 8.4 M player names

| workload | SQLite | PostgreSQL | verdict |
|---|---|---|---|
| steady war writes (~6 wars/s) with readers | equal | equal | tie |
| raw war writes, no readers | 100-137 wars/s, batch p99 2-5 s | 87-98 wars/s, p99 < 0.8 s | SQLite faster, PG smoother tail |
| war writes under heavy read load | 102-120 wars/s, reads freeze up to 3.6 s | 54-56 wars/s, reads never > 100 ms | SQLite throughput, PG latency |
| player-name search, warm median (rare / very common) | 2.8 / 71 ms | 9.3 / 207 ms | SQLite 3-4x faster |
| player-name writes | 2.1k rows/s (1.7k with readers) | 3.0k alone, 1.7k with readers, 2-4 s stalls | PG only wins without readers |
| player-name reads while writing | 37 q/s | 8 q/s | SQLite |
| add index on 91 M rows | 321 s, writer blocked the whole time | 569 s blocked / 864 s CONCURRENTLY, writer stall <= 10 s | PG keeps writing, SQLite builds faster |
| REINDEX big index | 624 s, writer blocked | 403 s blocked / 634 s CONCURRENTLY, stall <= 4 s | PG |
| ANALYZE war tables | 184 s, writer blocked | 5.5 s | PG |
| memory | 1.0-1.7 GB RSS | 2.7-3.9 GB PSS | SQLite |
| fresh load of 8.4 M player names + indexes | 413 s, 1.1 GB | 501 s, 1.4 GB | SQLite |

- PostgreSQL's only decisive advantage is **non-blocking maintenance** (DDL, REINDEX, ANALYZE; retention delete measured only on the fast
  desktop: 13 s vs 439 s). Its costs: ~3 GB extra RAM, a second process, a dump-based backup step, and a data directory that needs re-checking
  after platform upgrades. Revisit only if blocking maintenance on the war tables becomes an operational problem.
- On the small host PostgreSQL's GIN trigram search was 3-4x slower than SQLite FTS5 trigram, although the desktop run had them equal: a
  desktop result does not transfer. Also, FTS5 trigram returns nothing for queries under 3 characters (PostgreSQL falls back to a scan), and
  the engines fold some Unicode capitals differently (e.g. dotted capital I), so match counts can differ by a row.
- SQLite pain was fixed without a migration: drop redundant indexes, and do not run `ANALYZE` on the biggest tables nightly (SQLite >= 3.46
  computes exact row counts; the planner statistics barely matter once the redundant indexes are gone). Watch the row-count drift instead.
- A benchmark database created with the cluster's default locale used `en_US` collation, not `"C"`, so PostgreSQL's numbers above are
  slightly pessimistic; this cannot explain the 3-4x read gap.

## Running a PostgreSQL benchmark on a production host (process lessons)
- Take the bot out of service first (maintenance mode alone is not enough: the process keeps running; the tooling refuses while it does).
  Work from a **read-only copy** of the database, never the live file, and never over a network share.
- Run the tools as root: a 0700 benchmark directory is invisible to the normal admin user and the preflight reports a false failure.
- Every `psql` call made by a script needs `timeout=None` for COPY / index builds; the default 120 s killed a load that took 4 minutes on
  the slow host (the fast desktop had finished inside it). Run loads under `nohup` and read the log.
- `COPY` and `CREATE INDEX` use ring buffers: they do not fill `shared_buffers`, so an idle benchmark profile costs the bot almost nothing;
  measure memory as PSS per process, not RSS, and check `free` and swap during every long step.
- Not every NAS shell has `vmstat`, `iostat` etc.; use `free -m`, `/proc` and `ps`.
- Sequence that worked: snapshot copy -> extract to CSV -> load both engines -> maintenance scenarios -> write replay (3 runs) ->
  player-name load/query/write -> restore the defensive profile -> drop the benchmark databases and delete the bench directory
  (about 110 GB) -> remove the temporary deploy step.
- A later deployment should not keep benchmark tooling on the host: make any copy step temporary and delete it afterwards.
