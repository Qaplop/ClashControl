"""The nightly routine, the update-cycle gate and periodic_main's survival (plan
plans/tracker-0164-update-cycle-profile.md §14-15).

Build 235 let update cycles run during the history migration. On PROD (2026-12-20) the
migration failed with "database is locked", and the DB step closed the connection under the
tail of the cycle that had just ended; the exception ended periodic_main, and no cycle ran for
three hours. Build 236: the routine holds the cycle gate for its whole run again,
`nightly_routine_idle_event` marks it for the shutdown paths, migration transactions are
BEGIN IMMEDIATE, and periodic_main survives any exception of a cycle or its tail.
"""
# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportMissingParameterType=false, reportUnknownParameterType=false
from __future__ import annotations

import asyncio
import inspect
import os
from collections import deque
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

os.environ.setdefault("DISCORD_TOKEN", "test-token")
import ClashControl  # noqa: E402
import QBcore  # noqa: E402
from clashcontrol.db_manager import WarHistoryDB  # noqa: E402


@pytest.fixture(autouse=True)
def _restore_events() -> Iterator[None]:
    """Every test leaves the three events set, as the bot starts."""
    yield
    QBcore.db_maintenance_idle_event.set()
    QBcore.nightly_routine_idle_event.set()
    QBcore.cycle_idle_event.set()


@pytest.fixture
def _quiet_routine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the routine's steps that touch files, the stats cache or the heap."""
    monkeypatch.setattr(ClashControl, "_archive_move_nightly", lambda: None)

    async def _fake_warm(force_refresh: bool = False) -> None:
        return None

    monkeypatch.setattr(ClashControl, "_warm_global_db_stats_cache", _fake_warm)
    monkeypatch.setattr(QBcore, "nightly_maintenance_durations", deque(maxlen=10))


class _GateRecordingDB:
    """Fake db_manager that records both events' state at each step."""

    def __init__(self) -> None:
        self.seen: Dict[str, Dict[str, bool]] = {}

    def _snap(self, step: str) -> None:
        self.seen[step] = {
            "cycles_may_run": QBcore.db_maintenance_idle_event.is_set(),
            "routine_idle": QBcore.nightly_routine_idle_event.is_set(),
        }

    async def run_history_migration(self, time_budget_seconds: float, row_budget: int | None = None) -> None:
        self._snap("migration")

    async def purge_expired_cwl_events(self) -> None:
        self._snap("purge")

    def purge_stale_cwl_dm_refs_sync(self) -> None:
        return None

    def backfill_clan_created_at_from_first_war_sync(self) -> None:
        return None

    async def nightly_db_maintenance(self) -> str:
        self._snap("db_maintenance")
        return "OK"


@pytest.mark.asyncio
async def test_no_cycle_may_start_during_any_step_of_the_routine(_quiet_routine: None) -> None:
    db = _GateRecordingDB()
    await ClashControl.run_nightly_maintenance_routine(db, run_migration=True)

    for step in ("migration", "purge", "db_maintenance"):
        assert db.seen[step] == {"cycles_may_run": False, "routine_idle": False}, step
    assert QBcore.db_maintenance_idle_event.is_set()
    assert QBcore.nightly_routine_idle_event.is_set()


@pytest.mark.asyncio
async def test_events_are_set_again_when_the_db_step_fails(_quiet_routine: None) -> None:
    class _FailingDB(_GateRecordingDB):
        async def nightly_db_maintenance(self) -> str:
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await ClashControl.run_nightly_maintenance_routine(_FailingDB(), run_migration=False)

    assert QBcore.db_maintenance_idle_event.is_set()
    assert QBcore.nightly_routine_idle_event.is_set()


@pytest.mark.asyncio
async def test_routine_waits_for_a_running_cycle_before_its_first_step(_quiet_routine: None) -> None:
    db = _GateRecordingDB()
    QBcore.cycle_idle_event.clear()  # an update cycle is running
    task = asyncio.create_task(ClashControl.run_nightly_maintenance_routine(db, run_migration=True))
    for _ in range(20):
        await asyncio.sleep(0)

    assert db.seen == {}, "the routine started a step while a cycle was running"
    assert not QBcore.db_maintenance_idle_event.is_set(), "no new cycle may start meanwhile"

    QBcore.cycle_idle_event.set()  # the cycle ends
    assert await asyncio.wait_for(task, timeout=5) == "OK"
    assert db.seen["migration"]["cycles_may_run"] is False


def test_periodic_main_survives_any_exception_of_a_cycle_or_its_tail() -> None:
    """The try around main() catches every Exception, and its else-branch (the tail after a
    successful cycle, where PROD's 2026-12-20 crash happened) is itself one try that catches
    every Exception. Structural, because periodic_main can't run without the whole bot."""
    import ast
    import textwrap

    fn = ast.parse(textwrap.dedent(inspect.getsource(ClashControl.periodic_main))).body[0]
    cycle_try = next(
        node for node in ast.walk(fn)
        if isinstance(node, ast.Try)
        and any("await main()" in ast.unparse(stmt) for stmt in node.body)
    )

    def _catches_exception(t: ast.Try) -> bool:
        return any(isinstance(h.type, ast.Name) and h.type.id == "Exception" for h in t.handlers)

    assert _catches_exception(cycle_try), "an exception from main() would end periodic_main"
    assert len(cycle_try.orelse) == 1 and isinstance(cycle_try.orelse[0], ast.Try), (
        "the code after a cycle must be wrapped in one try"
    )
    assert _catches_exception(cycle_try.orelse[0]), "an exception after a cycle would end periodic_main"


@pytest.mark.asyncio
async def test_maintenance_shutdown_waits_for_the_routine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Maintenance Start, a cycle-end shutdown and the RSS restart all close the DB through
    do_maintenance_shutdown(); none may do it mid-migration."""
    import QBdiscordcmds

    monkeypatch.setattr(QBcore, "coc_client", None)
    monkeypatch.setattr(QBcore, "cleaned_up", False)
    monkeypatch.setattr(QBdiscordcmds.CACHE, "db_manager", None, raising=False)
    monkeypatch.setattr(ClashControl, "log_lifetime_stats", lambda: None)

    QBcore.nightly_routine_idle_event.clear()
    task = asyncio.create_task(QBdiscordcmds.do_maintenance_shutdown())
    for _ in range(20):
        await asyncio.sleep(0)
    assert not task.done()
    assert QBcore.cleaned_up is False

    QBcore.nightly_routine_idle_event.set()
    await asyncio.wait_for(task, timeout=5)
    assert QBcore.cleaned_up is True


def test_routine_no_longer_owns_the_cycle_phase_label() -> None:
    """The routine overlaps cycles, so it must not overwrite or restore current_cycle_phase."""
    src = inspect.getsource(ClashControl.run_nightly_maintenance_routine)
    assert "current_cycle_phase" not in src


def test_stall_sampler_marks_the_nightly_routine() -> None:
    from clashcontrol import loop_diagnostics

    QBcore.nightly_routine_idle_event.clear()
    assert loop_diagnostics._default_phase().endswith("+nightly-maintenance")
    QBcore.nightly_routine_idle_event.set()
    assert not loop_diagnostics._default_phase().endswith("+nightly-maintenance")


# ── Migration batches ────────────────────────────────────────────────────────────────────


def test_default_batch_size_is_the_class_constant() -> None:
    assert WarHistoryDB._MIGRATION_BATCH_ROWS == 20000
    default = inspect.signature(WarHistoryDB.run_history_migration).parameters["batch_size"].default
    assert default == WarHistoryDB._MIGRATION_BATCH_ROWS


@pytest.mark.asyncio
async def test_batches_use_precomputed_boundaries_and_move_every_row(tmp_path: Path) -> None:
    """Old-day rows interleaved by id with recent rows: every old row moves, no recent row
    does, and no batch runs the per-batch OFFSET probe (it sorted the whole day each time)."""
    db = WarHistoryDB()
    await db.initialize(str(tmp_path / "m.db"), str(tmp_path / "m_history.db"))
    try:
        assert db._conn is not None
        for i in range(10):
            for date, tag in (("2020-01-01", "#OLD"), ("2099-01-01", "#NEW")):
                await db._conn.execute(
                    "INSERT INTO main.war_attacks "
                    "(war_id, clan_tag, date, player_name, player_tag, th_level, stars) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (f"war_{tag}_{i}", tag, date, f"P{i}", f"#P{i}", 10, 3),
                )
        await db._conn.commit()

        statements: List[str] = []
        real_execute = db._conn.execute

        def _recording_execute(sql: str, *args: Any, **kwargs: Any) -> Any:
            statements.append(sql)
            return real_execute(sql, *args, **kwargs)

        db._conn.execute = _recording_execute  # type: ignore[method-assign]
        moved, completed = await db._migrate_date_window_batched(
            "war_attacks", "2020-01-01", "2020-01-02", batch_size=3
        )
        db._conn.execute = real_execute  # type: ignore[method-assign]

        assert (moved, completed) == (10, True)
        assert not any("OFFSET" in s for s in statements)
        # Write lock before the first read: a plain BEGIN failed with SQLITE_BUSY_SNAPSHOT.
        assert "BEGIN IMMEDIATE" in statements and "BEGIN" not in statements
        assert sum("ROW_NUMBER()" in s for s in statements) == 1
        # Boundaries at the 3rd, 6th and 9th row, then one unbounded batch for the 10th.
        assert sum(s.startswith("INSERT OR IGNORE INTO history.war_attacks") for s in statements) == 4

        cur = await db._conn.execute("SELECT clan_tag, COUNT(*) AS cnt FROM history.war_attacks GROUP BY clan_tag")
        assert {r["clan_tag"]: r["cnt"] for r in await cur.fetchall()} == {"#OLD": 10}
        cur = await db._conn.execute("SELECT clan_tag, COUNT(*) AS cnt FROM main.war_attacks GROUP BY clan_tag")
        assert {r["clan_tag"]: r["cnt"] for r in await cur.fetchall()} == {"#NEW": 10}
    finally:
        if db.conn:
            await db.conn.close()
