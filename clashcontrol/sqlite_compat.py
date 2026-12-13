"""SQLite FTS5 availability: probe it, and swap in `pysqlite3` when the stdlib SQLite lacks it.

Why this exists (2026-12-06): the bot's name search needs SQLite FTS5 with the trigram tokenizer, but
SQLite comes bundled with whichever Python runs the bot. On the PROD NAS the vendor/community
Python package updated (3.14.7-5 -> 3.14.10-6) to a build whose bundled SQLite 3.54.1 was compiled
without FTS5, and neither the NAS OS's own libsqlite3 (3.40.0) nor that package's has it. `pysqlite3-binary`
ships its own SQLite WITH FTS5 as a drop-in `sqlite3` replacement (cp314 x86_64 wheel verified).

`use_fts5_capable_sqlite()` is called once at the very top of ClashControl.py, before anything
imports `sqlite3` or `aiosqlite`. It only swaps when the stdlib module lacks FTS5 AND pysqlite3 is
installed AND has it, so DEV (stdlib SQLite with FTS5) is untouched and a missing pysqlite3 is not
an error — db_manager then degrades name search instead (see WarHistoryDB._fts5_available).

📖 ../clashcontrol/docs/DATABASE_ARCHITECTURE.md § player_name_search / player_name_fts
"""
from __future__ import annotations

import sys
from types import ModuleType
from typing import Optional, Tuple

# Oldest SQLite the code is written against. 3.35.0 is the binding one: `RETURNING` (db_manager.py) —
# above the trigram tokenizer (3.34.0, player_name_fts) and `ON CONFLICT ... DO UPDATE` (3.24.0).
# Raise it when a newer SQL feature goes in. DEV and PROD deliberately run different SQLite builds
# (stdlib on Windows, pysqlite3-binary on the NAS), so this floor — not an identical version — is
# what keeps them compatible.
MIN_SQLITE_VERSION: Tuple[int, int, int] = (3, 35, 0)

# Human-readable outcome of use_fts5_capable_sqlite(), logged at startup (the logger isn't
# necessarily configured yet when the shim runs).
STATUS: str = "not checked"


def probe_fts5_trigram(module: Optional[ModuleType] = None) -> Tuple[bool, str]:
    """Checks, with a real throwaway virtual table, that `module` (default: whatever `sqlite3`
    currently is — stdlib, or pysqlite3 after the shim) can do FTS5 with the trigram tokenizer,
    which is what player_name_fts needs. Returns (ok, detail).

    A real probe, not `sqlite_compileoption_used`: `CREATE VIRTUAL TABLE IF NOT EXISTS
    player_name_fts` is a silent no-op once the table exists, so a SQLite without FTS5 passes schema
    creation and only fails later inside the war-write transactions (`no such module: fts5`)."""
    if module is None:
        import sqlite3 as module  # resolved at call time, so it sees the shim
    conn = None
    try:
        conn = module.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE temp._fts5_probe USING fts5(name, tokenize='trigram')")
        conn.execute("INSERT INTO _fts5_probe (name) VALUES ('probe')")
        hit = conn.execute("SELECT COUNT(*) FROM _fts5_probe WHERE _fts5_probe MATCH '\"rob\"'").fetchone()[0]
        version = getattr(module, "sqlite_version", "?")
        if hit != 1:
            return False, f"FTS5 trigram MATCH returned {hit} rows for a known hit (SQLite {version})"
        return True, f"SQLite {version}"
    except Exception as e:  # sqlite3.Error subclasses of either module; a broken module must not crash startup
        return False, f"{e} (SQLite {getattr(module, 'sqlite_version', '?')})"
    finally:
        if conn is not None:
            conn.close()


def use_fts5_capable_sqlite() -> str:
    """Makes `import sqlite3` (and aiosqlite, which imports it) resolve to pysqlite3 when the stdlib
    SQLite has no FTS5 and pysqlite3 does. MUST run before anything imports sqlite3/aiosqlite — a
    module that already holds the stdlib one would then mix two sqlite3 modules (exception classes
    and Row types don't match across them). Idempotent. Returns (and stores in STATUS) the outcome."""
    global STATUS

    current = sys.modules.get("sqlite3")
    if current is not None and getattr(current, "__name__", "") == "pysqlite3":
        return STATUS  # already swapped (ClashControl.py is executed twice: __main__ + "ClashControl")

    import sqlite3 as stdlib_sqlite3
    ok, detail = probe_fts5_trigram(stdlib_sqlite3)
    if ok:
        STATUS = f"stdlib sqlite3 ({detail}, FTS5 ok)"
        return STATUS

    try:
        import pysqlite3  # type: ignore[import-not-found]
    except ImportError:
        STATUS = f"stdlib sqlite3 WITHOUT FTS5 ({detail}); pysqlite3-binary not installed — name search degraded"
        return STATUS

    p_ok, p_detail = probe_fts5_trigram(pysqlite3)
    if not p_ok:
        STATUS = f"stdlib sqlite3 WITHOUT FTS5 ({detail}); pysqlite3 present but also unusable ({p_detail})"
        return STATUS
    if "aiosqlite" in sys.modules:
        STATUS = (f"stdlib sqlite3 WITHOUT FTS5 ({detail}); pysqlite3 available but aiosqlite was already "
                  f"imported with the stdlib module — shim skipped (must run first)")
        return STATUS

    import pysqlite3.dbapi2  # type: ignore[import-not-found]  # noqa: F401
    sys.modules["sqlite3"] = pysqlite3
    sys.modules["sqlite3.dbapi2"] = sys.modules["pysqlite3.dbapi2"]
    STATUS = f"pysqlite3 ({p_detail}, FTS5 ok) replaces stdlib sqlite3 ({detail}, no FTS5)"
    return STATUS


def version_warning() -> Optional[str]:
    """Returns a warning text when the `sqlite3` module in use (after the shim) is older than
    MIN_SQLITE_VERSION, else None. Logged by ClashControl.py right after the `SQLite:` line."""
    import sqlite3
    version = tuple(getattr(sqlite3, "sqlite_version_info", (0, 0, 0)))
    if version >= MIN_SQLITE_VERSION:
        return None
    return (
        f"SQLite {getattr(sqlite3, 'sqlite_version', '?')} is older than the minimum "
        f"{'.'.join(map(str, MIN_SQLITE_VERSION))} this bot is written against (RETURNING, trigram FTS5) — "
        f"expect SQL errors; use a newer Python build or pysqlite3-binary"
    )
