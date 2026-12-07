"""Tracker #0155: nightly maintenance without the routine REINDEX.

* REINDEX took ~1,900 s every night (2026-10-12..17) whatever had changed; now it runs only when
  SQLite reported corruption (QBcore.db_reindex_requested, set by the log watcher).
* idx_wa_player_tag / idx_ws_clan_tag (and, Build 214, idx_wa_war_clan / idx_ws_war_id) are redundant;
  startup (WarHistoryDB.initialize -> _drop_superseded_indexes, NOT unattended nightly maintenance)
  drops them once (measured on a PROD copy: migration 1,264 -> 3,688 rows/s) and no longer builds them.
"""
# pyright: reportPrivateUsage=false
from __future__ import annotations

import logging
import sqlite3

import pytest

import QBcore
from clashcontrol.db_manager import (
    ANALYZE_SKIP_TABLES, HISTORY_WA_COUNT_KEY, SUPERSEDED_INDEXES, WAR_STATS_STALE_RATIO, WarHistoryDB,
    analyze_all_but_huge_tables, install_db_corruption_watcher, log_war_stats_staleness,
)


def _index_names(path: str) -> set:
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _no_pending_request():
    QBcore.db_reindex_requested = None
    yield
    QBcore.db_reindex_requested = None


@pytest.fixture
async def db(tmp_path):
    d = WarHistoryDB()
    paths = (str(tmp_path / "main.db"), str(tmp_path / "hist.db"))
    # 16 KB pages as on PROD: a fresh 4 KB file takes maintenance's one-time page-size VACUUM
    # path instead, which never REINDEXes.
    pre = sqlite3.connect(paths[0])
    pre.execute("PRAGMA page_size=16384")
    pre.execute("VACUUM")
    pre.close()
    await d.initialize(*paths)
    try:
        yield d, paths
    finally:
        await d.close()


async def _run_drop(d, caplog) -> str:
    caplog.clear()
    with caplog.at_level(logging.INFO):
        await d._drop_superseded_indexes()
    return caplog.text


class TestSupersededIndexes:
    async def test_startup_does_not_build_them(self, db, caplog):
        _, (main_path, hist_path) = db
        for path in (main_path, hist_path):
            names = _index_names(path)
            for old, new in SUPERSEDED_INDEXES:
                assert old not in names
                assert new in names

    async def test_startup_drops_them_where_the_composite_exists(self, db, caplog):
        d, (main_path, hist_path) = db
        # As on PROD before this change.
        for schema in ("main", "history"):
            await d._conn.execute(f"CREATE INDEX {schema}.idx_wa_player_tag ON war_attacks(player_tag)")
            await d._conn.execute(f"CREATE INDEX {schema}.idx_ws_clan_tag ON war_summary(clan_tag)")
        await d._conn.commit()

        logs = await _run_drop(d, caplog)

        for path in (main_path, hist_path):
            names = _index_names(path)
            assert "idx_wa_player_tag" not in names and "idx_ws_clan_tag" not in names
            assert "idx_wa_player_tag_date" in names and "idx_ws_clan_date" in names
        assert "Dropped main.idx_wa_player_tag" in logs
        assert "Dropped history.idx_ws_clan_tag" in logs

    async def test_build_214_drops_war_id_prefix_indexes_in_both_schemas(self, db, caplog):
        """idx_wa_war_clan / idx_ws_war_id are served by the UNIQUE constraints' automatic indexes."""
        d, (main_path, hist_path) = db
        for schema in ("main", "history"):
            await d._conn.execute(f"CREATE INDEX {schema}.idx_wa_war_clan ON war_attacks(war_id, clan_tag)")
            await d._conn.execute(f"CREATE INDEX {schema}.idx_ws_war_id ON war_summary(war_id)")
        await d._conn.commit()

        logs = await _run_drop(d, caplog)

        for path in (main_path, hist_path):
            names = _index_names(path)
            assert "idx_wa_war_clan" not in names and "idx_ws_war_id" not in names
            assert "sqlite_autoindex_war_attacks_1" in names
            assert "sqlite_autoindex_war_summary_1" in names
        assert "Dropped main.idx_wa_war_clan" in logs
        assert "Dropped history.idx_ws_war_id" in logs

        # A second startup is a no-op.
        assert "Dropped" not in await _run_drop(d, caplog)

    async def test_kept_when_the_composite_is_missing(self, db, caplog):
        d, (main_path, _) = db
        await d._conn.execute("DROP INDEX main.idx_wa_player_tag_date")
        await d._conn.execute("CREATE INDEX main.idx_wa_player_tag ON war_attacks(player_tag)")
        await d._conn.commit()

        await _run_drop(d, caplog)

        assert "idx_wa_player_tag" in _index_names(main_path)


    async def test_drop_failure_is_logged_and_does_not_block_startup(self, db, caplog):
        d, (main_path, _) = db
        await d._conn.execute("CREATE INDEX main.idx_wa_war_clan ON war_attacks(war_id, clan_tag)")
        await d._conn.commit()
        real = d._conn.execute

        async def failing(sql, *a, **k):
            if str(sql).startswith("DROP INDEX"):
                raise sqlite3.OperationalError("database is locked")
            return await real(sql, *a, **k)

        d._conn.execute = failing  # type: ignore[assignment]
        try:
            logs = await _run_drop(d, caplog)
        finally:
            d._conn.execute = real  # type: ignore[assignment]
        assert "Could not drop redundant index main.idx_wa_war_clan" in logs
        assert "idx_wa_war_clan" in _index_names(main_path)


class TestReindexOnDemand:
    async def test_no_request_no_reindex(self, db):
        d, _ = db
        result = await d.nightly_db_maintenance()
        assert "VACUUM" in result and "VACUUM pending" not in result  # the non-VACUUM path ran
        assert "REINDEX skipped," in result

    async def test_request_runs_reindex_and_clears_it(self, db):
        d, _ = db
        QBcore.db_reindex_requested = "test: database disk image is malformed"
        result = await d.nightly_db_maintenance()
        assert "REINDEX (requested)" in result
        assert QBcore.db_reindex_requested is None


class TestCorruptionWatcher:
    @pytest.fixture(autouse=True)
    def _watcher(self):
        install_db_corruption_watcher()
        install_db_corruption_watcher()  # idempotent
        root = logging.getLogger()
        watchers = [h for h in root.handlers if type(h).__name__ == "_DbCorruptionLogWatcher"]
        assert len(watchers) == 1
        yield
        for h in watchers:
            root.removeHandler(h)

    def test_error_with_corruption_text_requests_reindex(self):
        logging.error("[DB-QUERY-SYNC] something failed: database disk image is malformed")
        assert "malformed" in (QBcore.db_reindex_requested or "")

    def test_exception_text_counts_too(self):
        try:
            raise sqlite3.DatabaseError("database disk image is malformed")
        except sqlite3.DatabaseError:
            logging.error("[DB] query failed", exc_info=True)
        assert QBcore.db_reindex_requested

    def test_other_errors_and_warnings_do_not(self):
        logging.error("[DB] database is locked")
        logging.warning("database disk image is malformed")
        assert QBcore.db_reindex_requested is None

    def test_first_reason_is_kept(self):
        logging.error("first: database disk image is malformed")
        logging.error("second: database disk image is malformed")
        assert QBcore.db_reindex_requested.startswith("first")


class TestAnalyzeSkipsHugeTables:
    """Build 215: SQLite >= 3.46 reads every index of a table for an exact row count in ANALYZE (16 min on
    PROD, 8 s on 3.45.2); war_attacks / war_summary are skipped, everything else is still analyzed."""

    def _db(self, path):
        c = sqlite3.connect(path, isolation_level=None)
        for t in ("war_attacks", "war_summary", "small_one", "my tbl"):
            c.execute(f'CREATE TABLE "{t}" (id INTEGER PRIMARY KEY, k TEXT)')
            c.execute(f'CREATE INDEX "idx_{t.replace(" ", "_")}_k" ON "{t}"(k)')
            c.executemany(f'INSERT INTO "{t}" (k) VALUES (?)', [(str(i % 7),) for i in range(200)])
        return c

    def test_skips_the_huge_tables_and_analyzes_the_rest(self, tmp_path):
        c = self._db(str(tmp_path / "a.db"))
        done, failed = analyze_all_but_huge_tables(c, ["main"])
        tables = {r[0] for r in c.execute("SELECT DISTINCT tbl FROM sqlite_stat1")}
        assert tables == {"small_one", "my tbl"}
        assert (done, failed) == (2, 0)
        assert ANALYZE_SKIP_TABLES == {"war_attacks", "war_summary"}

    def test_covers_an_attached_schema(self, tmp_path):
        c = self._db(str(tmp_path / "a.db"))
        h = self._db(str(tmp_path / "h.db"))
        h.close()
        c.execute("ATTACH DATABASE ? AS history", (str(tmp_path / "h.db"),))
        done, _ = analyze_all_but_huge_tables(c, ["main", "history"])
        assert done == 4
        assert not list(c.execute("SELECT 1 FROM history.sqlite_stat1 WHERE tbl='war_attacks'"))

    async def test_nightly_maintenance_uses_the_helper_for_both_schemas(self, db, monkeypatch):
        """Step 3 must not call a bare ANALYZE (which would scan the war tables again). PRAGMA optimize may
        still analyze a table that has no statistics at all; that is intended and cheap once they exist."""
        import clashcontrol.db_manager as mod
        d, _ = db
        calls = []

        def fake(conn, schemas):
            calls.append(list(schemas))
            return (0, 0)

        monkeypatch.setattr(mod, "analyze_all_but_huge_tables", fake)
        result = await d.nightly_db_maintenance()
        assert calls == [["main", "history"]]
        assert "ANALYZE+optimize" in result


class TestWarStatsStaleness:
    """The skipped war tables' statistics age (history.war_attacks +~16 %/month); nightly warns at 1.5x."""

    def _conn(self, tmp_path, stat_rows, current):
        import json
        c = sqlite3.connect(str(tmp_path / "m.db"), isolation_level=None)
        c.execute("CREATE TABLE bot_metadata (key TEXT PRIMARY KEY, value TEXT)")
        if current is not None:
            c.execute("INSERT INTO bot_metadata VALUES (?, ?)", (HISTORY_WA_COUNT_KEY, json.dumps({"count": current})))
        h = sqlite3.connect(str(tmp_path / "h.db"), isolation_level=None)
        h.execute("CREATE TABLE war_attacks (id INTEGER PRIMARY KEY, k INT)")
        h.execute("CREATE INDEX i1 ON war_attacks(k)")
        h.execute("CREATE INDEX i_partial ON war_attacks(k) WHERE k = 0")
        h.executemany("INSERT INTO war_attacks (k) VALUES (?)", [(i % 5,) for i in range(50)])
        h.execute("ANALYZE")
        h.execute("UPDATE sqlite_stat1 SET stat = ? WHERE idx = 'i1'", (f"{stat_rows} 10",))
        h.execute("UPDATE sqlite_stat1 SET stat = '10 10' WHERE idx = 'i_partial'")
        h.close()
        c.execute("ATTACH DATABASE ? AS history", (str(tmp_path / "h.db"),))
        return c

    def test_ok_below_the_ratio(self, tmp_path, caplog):
        c = self._conn(tmp_path, 1000, 1200)
        with caplog.at_level(logging.INFO):
            ratio = log_war_stats_staleness(c)
        assert ratio == pytest.approx(1.2)
        assert "statistics OK" in caplog.text and "stale" not in caplog.text

    def test_warns_at_the_ratio(self, tmp_path, caplog):
        c = self._conn(tmp_path, 1000, int(1000 * WAR_STATS_STALE_RATIO))
        with caplog.at_level(logging.INFO):
            assert log_war_stats_staleness(c) >= WAR_STATS_STALE_RATIO
        assert any(r.levelno == logging.WARNING and "statistics are stale" in r.getMessage() for r in caplog.records)

    def test_partial_index_row_count_is_ignored(self, tmp_path):
        # i_partial says 10 rows; the table-wide count (1000) must be used, not the smallest/first one.
        c = self._conn(tmp_path, 1000, 1000)
        assert log_war_stats_staleness(c) == pytest.approx(1.0)

    def test_unavailable_is_none_and_never_raises(self, tmp_path):
        assert log_war_stats_staleness(self._conn(tmp_path, 1000, None)) is None
        bare = sqlite3.connect(":memory:")
        assert log_war_stats_staleness(bare) is None

