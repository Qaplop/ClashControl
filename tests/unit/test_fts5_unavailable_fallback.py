"""A SQLite build without FTS5 must degrade name search, never lose war data (2026-12-06).

Incident: the PROD NAS's Python package updated to a build whose bundled SQLite has no FTS5. The
`CREATE VIRTUAL TABLE IF NOT EXISTS player_name_fts` at startup is a no-op once the table exists,
so nothing failed until the first write to player_name_fts — which sits inside the war-write batch
transactions, so every orphaned-CWL / Phase-3 flush rolled back with `no such module: fts5`.

A real FTS5-less SQLite can't be conjured in a test, so the runtime failure is simulated by a
connection wrapper that raises SQLite's exact error for any statement touching player_name_fts.
"""
# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportMissingParameterType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportAttributeAccessIssue=false, reportReturnType=false, reportOptionalMemberAccess=false
from __future__ import annotations

import sqlite3
import threading
from typing import Any

import pytest

from clashcontrol import db_manager
from clashcontrol.db_manager import WarHistoryDB, _is_missing_fts5_error, probe_fts5_trigram

_FTS_AVAILABLE = probe_fts5_trigram()[0]
needs_fts5 = pytest.mark.skipif(not _FTS_AVAILABLE, reason="this SQLite has no FTS5")

_SCHEMA = [
    "CREATE TABLE player_name_index (player_tag TEXT PRIMARY KEY, player_name TEXT NOT NULL, last_seen TEXT NOT NULL)",
    "CREATE TABLE player_name_search (player_tag TEXT PRIMARY KEY, name TEXT NOT NULL, name_lower TEXT NOT NULL)",
]
_FTS_SCHEMA = (
    "CREATE VIRTUAL TABLE player_name_fts USING fts5(player_tag UNINDEXED, name, tokenize='trigram')"
)


def _make_db(tmp_path, *, with_fts: bool) -> WarHistoryDB:
    db_path = str(tmp_path / "t.db")
    conn = sqlite3.connect(db_path)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    if with_fts:
        conn.execute(_FTS_SCHEMA)
    conn.commit()
    conn.close()
    dm = WarHistoryDB.__new__(WarHistoryDB)
    dm.db_path = db_path
    dm._pool = None
    dm._sync_write_lock = threading.Lock()
    return dm


class _NoFts5Conn:
    """Wraps a sqlite3 connection; any statement touching player_name_fts fails the way a SQLite
    built without FTS5 does."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def _check(self, sql: str) -> None:
        if "player_name_fts" in sql:
            raise sqlite3.OperationalError("no such module: fts5")

    def execute(self, sql: str, *a: Any) -> Any:
        self._check(sql)
        return self._conn.execute(sql, *a)

    def executemany(self, sql: str, *a: Any) -> Any:
        self._check(sql)
        return self._conn.executemany(sql, *a)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def _rows(db_path: str, sql: str) -> list[tuple]:
    c = sqlite3.connect(db_path)
    try:
        return c.execute(sql).fetchall()
    finally:
        c.close()


class TestProbe:
    def test_probe_reports_a_boolean_and_detail(self):
        ok, detail = probe_fts5_trigram()
        assert isinstance(ok, bool) and "SQLite" in detail

    def test_probe_false_when_virtual_table_creation_fails(self, monkeypatch):
        real_connect = sqlite3.connect

        class _Conn(_NoFts5Conn):
            def _check(self, sql: str) -> None:
                if "fts5" in sql.lower():
                    raise sqlite3.OperationalError("no such module: fts5")

        monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: _Conn(real_connect(*a, **k)))
        ok, detail = probe_fts5_trigram()
        assert ok is False and "no such module" in detail

    def test_missing_module_error_detection(self):
        assert _is_missing_fts5_error(sqlite3.OperationalError("no such module: fts5"))
        assert _is_missing_fts5_error(sqlite3.OperationalError("no such tokenizer: trigram"))
        assert not _is_missing_fts5_error(sqlite3.OperationalError("database is locked"))


class TestWriteIsFailSoft:
    def test_runtime_no_such_module_does_not_abort_the_batch(self, tmp_path):
        """The incident: the FTS write raised inside the war transaction and rolled it back."""
        dm = _make_db(tmp_path, with_fts=False)
        raw = sqlite3.connect(dm.db_path)
        raw.row_factory = sqlite3.Row
        conn = _NoFts5Conn(raw)
        raw.execute("INSERT INTO player_name_index VALUES ('#OLD', 'Old', '2020')")  # earlier work in the same txn
        rows = [{"PlayerID": "#A1", "Player": "Alice", "Date": "2026-01-01T10:00"}]

        dm._upsert_player_name_index_in_conn(conn, rows)  # must not raise
        raw.commit()
        raw.close()

        assert dm._fts5_available is False
        assert _rows(dm.db_path, "SELECT player_tag FROM player_name_index ORDER BY 1") == [("#A1",), ("#OLD",)]
        assert _rows(dm.db_path, "SELECT player_tag, name FROM player_name_search") == [("#A1", "Alice")]

    def test_flag_off_skips_fts_entirely(self, tmp_path):
        dm = _make_db(tmp_path, with_fts=False)  # no FTS table at all: touching it would raise "no such table"
        dm._fts5_available = False
        raw = sqlite3.connect(dm.db_path)
        raw.row_factory = sqlite3.Row
        dm._upsert_player_name_index_in_conn(raw, [{"PlayerID": "#B", "Player": "Bob", "Date": "2026-01-01"}])
        raw.commit()
        raw.close()
        assert _rows(dm.db_path, "SELECT name FROM player_name_search") == [("Bob",)]

    def test_update_player_name_index_sync_survives_without_fts(self, tmp_path):
        dm = _make_db(tmp_path, with_fts=False)
        dm._fts5_available = False
        dm.update_player_name_index_sync([("#C", "Cara", "2026-12-01")])
        assert _rows(dm.db_path, "SELECT player_name FROM player_name_index") == [("Cara",)]
        assert _rows(dm.db_path, "SELECT name FROM player_name_search") == [("Cara",)]

    def test_unrelated_errors_still_propagate(self, tmp_path):
        """Only the missing-module signature is swallowed; a real failure must still surface."""
        dm = _make_db(tmp_path, with_fts=False)  # FTS table missing -> "no such table", not "no such module"
        raw = sqlite3.connect(dm.db_path)
        raw.row_factory = sqlite3.Row
        with pytest.raises(sqlite3.OperationalError, match="no such table"):
            dm._upsert_player_name_index_in_conn(raw, [{"PlayerID": "#D", "Player": "Dan", "Date": "2026-01-01"}])
        raw.close()


class TestSearchFallback:
    def _seed(self, dm: WarHistoryDB) -> None:
        raw = sqlite3.connect(dm.db_path)
        raw.executemany(
            "INSERT INTO player_name_search (player_tag, name, name_lower) VALUES (?, ?, ?)",
            [("#1", "Bob-Smith", "bob-smith"), ("#2", "ROBERT", "robert"), ("#3", "Alice", "alice"),
             ("#4", "xxBOBxx", "xxbobxx")],
        )
        raw.commit()
        raw.close()

    def test_substring_case_insensitive_sorted(self, tmp_path):
        dm = _make_db(tmp_path, with_fts=False)
        dm._fts5_available = False
        self._seed(dm)
        got = dm.search_player_names_sync("BOB")
        assert [r["player_tag"] for r in got] == ["#1", "#4"]  # Bob-Smith, xxBOBxx — not ROBERT/Alice

    def test_punctuation_is_literal(self, tmp_path):
        dm = _make_db(tmp_path, with_fts=False)
        dm._fts5_available = False
        self._seed(dm)
        assert [r["player_tag"] for r in dm.search_player_names_sync("bob-smith")] == ["#1"]
        assert dm.search_player_names_sync('b"b') == []

    def test_short_query_and_limit(self, tmp_path):
        dm = _make_db(tmp_path, with_fts=False)
        dm._fts5_available = False
        self._seed(dm)
        assert dm.search_player_names_sync("bo") == []
        assert len(dm.search_player_names_full_sync("bob", hard_cap=1)) == 1

    def test_runtime_failure_in_search_falls_back_and_flags(self, tmp_path, monkeypatch):
        dm = _make_db(tmp_path, with_fts=False)
        self._seed(dm)
        monkeypatch.setattr(dm, "_sync_conn", _wrap_sync_conn(dm))
        got = dm.search_player_names_sync("alice")
        assert [r["player_tag"] for r in got] == ["#3"]
        assert dm._fts5_available is False

    @needs_fts5
    def test_fallback_matches_fts_results(self, tmp_path):
        """Same needle, same rows, same order whether FTS5 or the fallback answers."""
        dm = _make_db(tmp_path, with_fts=True)
        self._seed(dm)
        raw = sqlite3.connect(dm.db_path)
        raw.execute("INSERT INTO player_name_fts (rowid, player_tag, name) SELECT rowid, player_tag, name FROM player_name_search")
        raw.commit()
        raw.close()
        via_fts = dm.search_player_names_sync("bob")
        dm._fts5_available = False
        assert dm.search_player_names_sync("bob") == via_fts


class TestBackfill:
    @pytest.mark.asyncio
    async def test_unavailable_marks_stale_and_never_touches_fts(self, tmp_path):
        dm = _make_db(tmp_path, with_fts=False)  # touching player_name_fts would raise
        dm._fts5_available = False
        raw = sqlite3.connect(dm.db_path)
        raw.execute("INSERT INTO player_name_index VALUES ('#A', 'Ann', '2026-01-01')")
        raw.commit()
        raw.close()
        meta: dict[str, str] = {}

        async def _get(k):
            return meta.get(k)

        async def _set(k, v):
            meta[k] = v

        class _Cur:
            def __init__(self, sql):
                self.sql = sql

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def fetchone(self):
                return _rows(dm.db_path, self.sql)[0]

        class _AConn:
            def execute(self, sql):
                return _Cur(sql)

        dm.conn = _AConn()
        dm.get_bot_metadata = _get
        dm.set_bot_metadata = _set
        await dm._backfill_player_name_search_if_needed()

        assert meta[db_manager.PLAYER_NAME_FTS_ROWID_SCHEME_KEY] == db_manager.PLAYER_NAME_FTS_STALE_VALUE
        assert _rows(dm.db_path, "SELECT name FROM player_name_search") == [("Ann",)]

    @needs_fts5
    @pytest.mark.asyncio
    async def test_stale_marker_forces_rebuild_once_fts5_is_back(self, tmp_path):
        dm = _make_db(tmp_path, with_fts=True)
        raw = sqlite3.connect(dm.db_path)
        raw.execute("INSERT INTO player_name_index VALUES ('#A', 'Ann', '2026-01-01')")
        raw.commit()
        raw.close()
        meta = {db_manager.PLAYER_NAME_FTS_ROWID_SCHEME_KEY: db_manager.PLAYER_NAME_FTS_STALE_VALUE}

        async def _get(k):
            return meta.get(k)

        async def _set(k, v):
            meta[k] = v

        class _Cur:
            def __init__(self, sql):
                self.sql = sql

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def fetchone(self):
                return _rows(dm.db_path, self.sql)[0]

        class _AConn:
            def execute(self, sql):
                return _Cur(sql)

        dm.conn = _AConn()
        dm.get_bot_metadata = _get
        dm.set_bot_metadata = _set
        await dm._backfill_player_name_search_if_needed()

        assert meta[db_manager.PLAYER_NAME_FTS_ROWID_SCHEME_KEY] == db_manager.PLAYER_NAME_FTS_ROWID_SCHEME_VALUE
        assert _rows(dm.db_path, "SELECT name FROM player_name_fts") == [("Ann",)]


def _wrap_sync_conn(dm: WarHistoryDB):
    """Replacement _sync_conn yielding a connection whose FTS statements fail like a no-FTS5 build."""
    from contextlib import contextmanager

    @contextmanager
    def _cm():
        raw = sqlite3.connect(dm.db_path)
        raw.row_factory = sqlite3.Row
        try:
            yield _NoFts5Conn(raw)
        finally:
            raw.close()

    return _cm
