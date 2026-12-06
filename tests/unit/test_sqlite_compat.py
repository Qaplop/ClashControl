"""clashcontrol.sqlite_compat: swap pysqlite3 in for `sqlite3` only when the stdlib SQLite has no FTS5.

PROD NAS, 2026-12-05: the Python package's bundled SQLite lost FTS5. pysqlite3-binary (SQLite with FTS5,
verified on the NAS: 3.51.1, cp314 x86_64 wheel) is the drop-in. These tests use fake modules, since a real
FTS5-less SQLite can't be conjured on the dev machine.
"""
# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportMissingParameterType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportAttributeAccessIssue=false
from __future__ import annotations

import sys
from types import ModuleType
from typing import Any

import pytest

from clashcontrol import sqlite_compat


class _FakeConn:
    def __init__(self, fts5: bool) -> None:
        self._fts5 = fts5

    def execute(self, sql: str, *a: Any) -> "_FakeConn":
        if not self._fts5 and "fts5" in sql.lower():
            raise Exception("no such module: fts5")
        return self

    def fetchone(self) -> tuple[int]:
        return (1,)

    def close(self) -> None:
        pass


def _fake_sqlite(name: str, version: str, *, fts5: bool) -> ModuleType:
    m = ModuleType(name)
    m.sqlite_version = version  # type: ignore[attr-defined]
    m.connect = lambda *a, **k: _FakeConn(fts5)  # type: ignore[attr-defined]
    return m


@pytest.fixture
def isolated(monkeypatch):
    """Start every test with a clean slate: no aiosqlite 'already imported', status reset."""
    monkeypatch.delitem(sys.modules, "aiosqlite", raising=False)
    monkeypatch.setattr(sqlite_compat, "STATUS", "not checked")
    return monkeypatch


def _install(mp, *, stdlib_fts5: bool, pysqlite3: ModuleType | None) -> ModuleType:
    stdlib = _fake_sqlite("sqlite3", "3.54.1", fts5=stdlib_fts5)
    mp.setitem(sys.modules, "sqlite3", stdlib)
    if pysqlite3 is None:
        mp.setitem(sys.modules, "pysqlite3", None)  # makes `import pysqlite3` raise ImportError
    else:
        mp.setitem(sys.modules, "pysqlite3", pysqlite3)
        mp.setitem(sys.modules, "pysqlite3.dbapi2", ModuleType("pysqlite3.dbapi2"))
    return stdlib


class TestProbe:
    def test_probe_on_fake_modules(self):
        assert sqlite_compat.probe_fts5_trigram(_fake_sqlite("x", "1.0", fts5=True)) == (True, "SQLite 1.0")
        ok, detail = sqlite_compat.probe_fts5_trigram(_fake_sqlite("x", "1.0", fts5=False))
        assert ok is False and "no such module" in detail and "1.0" in detail

    def test_probe_default_module_is_whatever_sqlite3_currently_is(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "sqlite3", _fake_sqlite("sqlite3", "9.9", fts5=True))
        assert sqlite_compat.probe_fts5_trigram() == (True, "SQLite 9.9")


class TestSwap:
    def test_stdlib_with_fts5_is_left_alone(self, isolated):
        stdlib = _install(isolated, stdlib_fts5=True, pysqlite3=_fake_sqlite("pysqlite3", "3.51.1", fts5=True))
        status = sqlite_compat.use_fts5_capable_sqlite()
        assert sys.modules["sqlite3"] is stdlib
        assert "FTS5 ok" in status and "pysqlite3" not in status

    def test_stdlib_without_fts5_gets_pysqlite3(self, isolated):
        py3 = _fake_sqlite("pysqlite3", "3.51.1", fts5=True)
        _install(isolated, stdlib_fts5=False, pysqlite3=py3)
        status = sqlite_compat.use_fts5_capable_sqlite()
        assert sys.modules["sqlite3"] is py3
        assert sys.modules["sqlite3.dbapi2"] is sys.modules["pysqlite3.dbapi2"]
        assert "pysqlite3" in status and "3.51.1" in status and sqlite_compat.STATUS == status

    def test_idempotent_second_call_keeps_the_swap(self, isolated):
        py3 = _fake_sqlite("pysqlite3", "3.51.1", fts5=True)
        _install(isolated, stdlib_fts5=False, pysqlite3=py3)
        first = sqlite_compat.use_fts5_capable_sqlite()
        assert sqlite_compat.use_fts5_capable_sqlite() == first
        assert sys.modules["sqlite3"] is py3

    def test_no_pysqlite3_installed_degrades_without_error(self, isolated):
        stdlib = _install(isolated, stdlib_fts5=False, pysqlite3=None)
        status = sqlite_compat.use_fts5_capable_sqlite()
        assert sys.modules["sqlite3"] is stdlib
        assert "WITHOUT FTS5" in status and "not installed" in status

    def test_pysqlite3_without_fts5_is_not_swapped_in(self, isolated):
        stdlib = _install(isolated, stdlib_fts5=False, pysqlite3=_fake_sqlite("pysqlite3", "3.0", fts5=False))
        status = sqlite_compat.use_fts5_capable_sqlite()
        assert sys.modules["sqlite3"] is stdlib and "also unusable" in status

    def test_too_late_when_aiosqlite_already_imported(self, isolated):
        """Swapping after aiosqlite grabbed the stdlib module would mix two sqlite3 modules."""
        stdlib = _install(isolated, stdlib_fts5=False, pysqlite3=_fake_sqlite("pysqlite3", "3.51.1", fts5=True))
        isolated.setitem(sys.modules, "aiosqlite", ModuleType("aiosqlite"))
        status = sqlite_compat.use_fts5_capable_sqlite()
        assert sys.modules["sqlite3"] is stdlib and "already" in status


class TestWiring:
    def test_shim_runs_before_any_sqlite_importing_module(self):
        """Structural guard: ClashControl.py must call the shim before importing anything from the
        clashcontrol package (db_manager/aiosqlite) or the QB* modules, or the swap is too late."""
        import re
        src = open("ClashControl.py", encoding="utf-8").read()
        call = src.index("sqlite_compat.use_fts5_capable_sqlite()")
        first_heavy = re.search(r"^(?:from|import) (?:clashcontrol\.(?!sqlite_compat)|QB|aiosqlite|sqlite3|discord)", src, re.M)
        assert first_heavy is not None and call < first_heavy.start()

    def test_db_manager_reexports_the_one_probe(self):
        from clashcontrol import db_manager
        assert db_manager.probe_fts5_trigram is sqlite_compat.probe_fts5_trigram


class TestVersionGuard:
    def test_current_version_meets_the_floor(self):
        assert sqlite_compat.version_warning() is None

    def test_old_version_warns_with_the_numbers(self, monkeypatch):
        old = ModuleType("sqlite3")
        old.sqlite_version = "3.31.1"  # type: ignore[attr-defined]
        old.sqlite_version_info = (3, 31, 1)  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "sqlite3", old)
        msg = sqlite_compat.version_warning()
        assert msg is not None and "3.31.1" in msg and "3.35.0" in msg

    def test_exact_floor_is_accepted(self, monkeypatch):
        m = ModuleType("sqlite3")
        m.sqlite_version_info = sqlite_compat.MIN_SQLITE_VERSION  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "sqlite3", m)
        assert sqlite_compat.version_warning() is None

    def test_floor_covers_the_features_the_code_uses(self):
        """RETURNING needs 3.35.0; if it stays in db_manager the floor must not drop below it."""
        src = open("clashcontrol/db_manager.py", encoding="utf-8").read()
        if "RETURNING" in src:
            assert sqlite_compat.MIN_SQLITE_VERSION >= (3, 35, 0)

    def test_requirements_pin_pysqlite3_exactly(self):
        line = [l for l in open("requirements.txt", encoding="utf-8").read().splitlines() if l.startswith("pysqlite3-binary")]
        assert len(line) == 1 and "==" in line[0] and ">=" not in line[0]
