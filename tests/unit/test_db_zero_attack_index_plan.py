"""Lookups over war_attacks must never use idx_wa_zero_attacks (tracker #0164, Build 234).

The partial index exists for one COUNT in get_global_db_statistics_sync(). Its PROD planner
statistics claim ~1,000 rows per value, but all ~24M of its rows have attack_order = 0, so from
~128 player tags on SQLite chose it for get_player_attack_history_sync()'s zero-attack query and
walked the whole index: ~100 s per call, 4 calls per cycle for a 143-player clan family. The
lookups write "+attack_order = 0". This test loads PROD's statistics and checks every plan.
"""
# pyright: reportPrivateUsage=false
from __future__ import annotations

import contextlib
import sqlite3
import threading
from pathlib import Path
from typing import Any, Generator, Iterator, List, Sequence

import pytest

from clashcontrol.db_manager import WarHistoryDB, _create_history_schema_sync

from tests.unit.test_db_player_attack_history import _CREATE_WAR_ATTACKS, _CREATE_WAR_SUMMARY

_INDEXES = (
    "CREATE INDEX IF NOT EXISTS {s}idx_wa_clan_date ON war_attacks(clan_tag, date)",
    "CREATE INDEX IF NOT EXISTS {s}idx_wa_zero_attacks ON war_attacks(attack_order) WHERE attack_order = 0",
    "CREATE INDEX IF NOT EXISTS {s}idx_wa_player_tag_date ON war_attacks(player_tag, date)",
    "CREATE INDEX IF NOT EXISTS {s}idx_wa_date ON war_attacks(date)",
)
# sqlite_stat1 rows as on PROD (2026-12-18 copy): table/index, stat.
_PROD_STATS = {
    "main": [
        ("war_attacks", "idx_wa_date", "87863975 334"),
        ("war_attacks", "idx_wa_player_tag_date", "87863975 20 2"),
        ("war_attacks", "idx_wa_zero_attacks", "7621864 1001"),
        ("war_attacks", "idx_wa_clan_date", "87863975 334 17"),
        ("war_attacks", "sqlite_autoindex_war_attacks_1", "87863975 22 2 1"),
    ],
    "history": [
        ("war_attacks", "idx_wa_player_tag_date", "182635478 27 2"),
        ("war_attacks", "idx_wa_zero_attacks", "16526612 1001"),
        ("war_attacks", "idx_wa_clan_date", "182635478 201 24"),
        ("war_attacks", "sqlite_autoindex_war_attacks_1", "182635478 22 1 1"),
    ],
}


class _PlanRecorder:
    """sqlite3.Connection proxy that records the query plan of every SELECT/WITH statement."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.plans: List[str] = []

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        head = sql.lstrip().upper()
        if head.startswith(("SELECT", "WITH")):
            self.plans.extend(r[3] for r in self._conn.execute("EXPLAIN QUERY PLAN " + sql, params))
        return self._conn.execute(sql, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[tuple[WarHistoryDB, _PlanRecorder]]:
    main_path = str(tmp_path / "clashcontrol.db")
    hist_path = str(tmp_path / "clashcontrol_history.db")
    setup = sqlite3.connect(main_path)
    setup.execute(_CREATE_WAR_ATTACKS)
    setup.execute(_CREATE_WAR_SUMMARY)
    for ix in _INDEXES:
        setup.execute(ix.format(s=""))
    setup.execute("ATTACH DATABASE ? AS history", (hist_path,))
    _create_history_schema_sync(setup)
    for ix in _INDEXES:
        setup.execute(ix.format(s="history."))
    for schema, rows in _PROD_STATS.items():
        setup.execute(f"ANALYZE {schema}")  # creates {schema}.sqlite_stat1
        setup.execute(f"DELETE FROM {schema}.sqlite_stat1")
        setup.executemany(f"INSERT INTO {schema}.sqlite_stat1 VALUES (?,?,?)", rows)
    setup.commit()
    setup.close()

    conn = sqlite3.connect(main_path)  # a fresh connection reads the statistics
    conn.row_factory = sqlite3.Row
    conn.execute("ATTACH DATABASE ? AS history", (hist_path,))
    recorder = _PlanRecorder(conn)
    dm = WarHistoryDB.__new__(WarHistoryDB)
    dm.db_path = main_path
    dm.history_db_path = hist_path
    dm._pool = None
    dm._sync_write_lock = threading.Lock()

    @contextlib.contextmanager
    def _conn() -> Generator[Any]:
        yield recorder

    dm._sync_conn = _conn  # type: ignore[method-assign]
    yield dm, recorder
    conn.close()


def _uses_zero_index(plans: List[str]) -> bool:
    return any("idx_wa_zero_attacks" in p for p in plans)


@pytest.mark.parametrize("n_tags", [1, 127, 128, 143, 400])
def test_player_attack_history_never_uses_zero_attack_index(db: tuple[WarHistoryDB, _PlanRecorder], n_tags: int) -> None:
    dm, rec = db
    dm.get_player_attack_history_sync([f"#P{i:05d}" for i in range(n_tags)], 12, 2026)
    assert rec.plans
    assert not _uses_zero_index(rec.plans), rec.plans


def test_clan_attack_history_never_uses_zero_attack_index(db: tuple[WarHistoryDB, _PlanRecorder]) -> None:
    dm, rec = db
    dm.get_clan_attack_history_sync("#CLAN", 12, 2026)
    assert rec.plans
    assert not _uses_zero_index(rec.plans), rec.plans


def test_player_war_history_never_uses_zero_attack_index(db: tuple[WarHistoryDB, _PlanRecorder]) -> None:
    dm, rec = db
    dm.get_player_war_history_sync("#P00001")
    assert rec.plans
    assert not _uses_zero_index(rec.plans), rec.plans
