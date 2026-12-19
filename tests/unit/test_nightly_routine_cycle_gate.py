"""Update cycles keep running during the nightly history migration (Build 235, plan
plans/tracker-0164-update-cycle-profile.md §14).

On PROD the routine held the cycle gate for all of its 45 minutes, 40 of them the migration,
so no cycle ran. Now the gate (`db_maintenance_idle_event`) is held only for the archive move
and the EXCLUSIVE-lock DB step, `nightly_routine_idle_event` marks the whole routine for the
shutdown paths, and the migration's transactions are small enough to share the write lock
with a running cycle.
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
async def test_cycles_run_during_migration_but_not_during_db_step(_quiet_routine: None) -> None:
    db = _GateRecordingDB()
    await ClashControl.run_nightly_maintenance_routine(db, run_migration=True)

    assert db.seen["migration"] == {"cycles_may_run": True, "routine_idle": False}
    assert db.seen["purge"] == {"cycles_may_run": True, "routine_idle": False}
    assert db.seen["db_maintenance"] == {"cycles_may_run": False, "routine_idle": False}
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
async def test_db_step_waits_for_the_running_cycle(_quiet_routine: None) -> None:
    """A cycle that started during the migration finishes before the EXCLUSIVE-lock step."""
    db = _GateRecordingDB()
    migration_reached = asyncio.Event()
    original = db.run_history_migration

    async def _migration_starts_a_cycle(time_budget_seconds: float, row_budget: int | None = None) -> None:
        await original(time_budget_seconds, row_budget)
        QBcore.cycle_idle_event.clear()  # an update cycle is now running
        migration_reached.set()

    db.run_history_migration = _migration_starts_a_cycle  # type: ignore[method-assign]
    task = asyncio.create_task(ClashControl.run_nightly_maintenance_routine(db, run_migration=True))
    await migration_reached.wait()
    for _ in range(20):
        await asyncio.sleep(0)

    assert "db_maintenance" not in db.seen, "DB step started while a cycle was running"
    assert not QBcore.db_maintenance_idle_event.is_set(), "no new cycle may start meanwhile"

    QBcore.cycle_idle_event.set()  # the cycle ends
    assert await asyncio.wait_for(task, timeout=5) == "OK"
    assert db.seen["db_maintenance"]["cycles_may_run"] is False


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


def test_default_batch_keeps_transactions_under_the_pool_busy_timeout() -> None:
    """~940 rows/s on PROD: 2,000 rows is ~2 s, under the sync pool's 5 s busy_timeout."""
    assert WarHistoryDB._MIGRATION_BATCH_ROWS == 2000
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
