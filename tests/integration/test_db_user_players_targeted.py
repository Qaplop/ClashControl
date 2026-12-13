"""Row-level user_players writes for the UNASSIGNED pool (tracker #0166).

upsert_user_players / delete_user_players must touch only the given rows: every other pool row keeps
its id and added_at (proof that nothing was rewritten), and DB-owned CWL preferences survive.
"""
from __future__ import annotations

from typing import Any, AsyncIterator, Dict, List
from unittest.mock import AsyncMock

import pytest


@pytest.fixture
async def db(tmp_path: Any) -> AsyncIterator[Any]:
    from clashcontrol.db_manager import WarHistoryDB

    manager = WarHistoryDB()
    await manager.initialize(str(tmp_path / "clashcontrol_test.db"))
    try:
        yield manager
    finally:
        await manager.close()


def _pool(n: int) -> List[Dict[str, Any]]:
    return [{"player_tag": f"#U{i}", "player_name": f"U{i}", "th_level": 10, "current_clan_tag": None}
            for i in range(n)]


async def _rows(db: Any, discord_id: str = "UNASSIGNED") -> Dict[str, Dict[str, Any]]:
    cursor = await db.conn.execute(
        "SELECT id, player_tag, player_name, th_level, current_clan_tag, verified, added_at, "
        "cwl_permanent_optout, cwl_default_preferred_league_rank "
        "FROM user_players WHERE discord_id = ?", (discord_id,))
    return {r["player_tag"]: dict(r) for r in await cursor.fetchall()}


@pytest.mark.integration
class TestUpsertUserPlayers:
    async def test_one_changed_player_writes_only_its_row(self, db: Any) -> None:
        await db.save_user("UNASSIGNED", {"display_name": "UNASSIGNED", "players": _pool(50)})
        before = await _rows(db)

        await db.upsert_user_players("UNASSIGNED", "UNASSIGNED", [
            {"player_tag": "#U7", "player_name": "Renamed", "th_level": 14, "current_clan_tag": None},
        ])

        after = await _rows(db)
        assert len(after) == 50
        assert after["#U7"]["player_name"] == "Renamed" and after["#U7"]["th_level"] == 14
        assert after["#U7"]["id"] == before["#U7"]["id"]  # updated in place, not re-inserted
        for tag, row in before.items():
            if tag != "#U7":
                assert after[tag] == row  # id, added_at and values untouched

    async def test_new_player_is_inserted_and_users_row_created(self, db: Any) -> None:
        await db.upsert_user_players("UNASSIGNED", "UNASSIGNED", [
            {"player_tag": "#NEW", "player_name": "New", "th_level": 9, "current_clan_tag": None,
             "cwl_permanent_optout": True, "cwl_default_preferred_league_rank": "Crystal League I"},
        ])
        user = await db.get_user("UNASSIGNED")
        assert user is not None and user["display_name"] == "UNASSIGNED"
        row = (await _rows(db))["#NEW"]
        assert row["cwl_permanent_optout"] == 1  # a new row takes the dict's preferences
        assert row["cwl_default_preferred_league_rank"] == "Crystal League I"

    async def test_existing_users_row_is_not_overwritten(self, db: Any) -> None:
        await db.save_user("42", {"display_name": "Real Name", "user_language": "de",
                                  "players": [{"player_tag": "#A", "player_name": "A"}]})
        await db.upsert_user_players("42", "42", [{"player_tag": "#B", "player_name": "B"}])
        user = await db.get_user("42")
        assert user is not None
        assert user["display_name"] == "Real Name" and user["user_language"] == "de"
        assert sorted(p["player_tag"] for p in user["players"]) == ["#A", "#B"]

    async def test_cwl_preferences_of_an_existing_row_are_kept(self, db: Any) -> None:
        await db.save_user("UNASSIGNED", {"display_name": "UNASSIGNED", "players": _pool(3)})
        await db.conn.execute(
            "UPDATE user_players SET cwl_permanent_optout = 1 WHERE player_tag = '#U1'")
        await db.conn.commit()

        # The in-memory dict has no preference (stale): the DB value must win.
        await db.upsert_user_players("UNASSIGNED", "UNASSIGNED", [
            {"player_tag": "#U1", "player_name": "U1", "th_level": 15, "current_clan_tag": None},
        ])
        row = (await _rows(db))["#U1"]
        assert row["th_level"] == 15
        assert row["cwl_permanent_optout"] == 1

    async def test_duplicate_tag_in_input_first_wins(self, db: Any) -> None:
        await db.upsert_user_players("UNASSIGNED", "UNASSIGNED", [
            {"player_tag": "#D", "player_name": "First"},
            {"player_tag": "#D", "player_name": "Second"},
        ])
        assert (await _rows(db))["#D"]["player_name"] == "First"

    async def test_known_clan_tag_is_stored(self, db: Any) -> None:
        await db.upsert_user_players("UNASSIGNED", "UNASSIGNED", [
            {"player_tag": "#C", "player_name": "C", "current_clan_tag": "#CLANX"},
        ])
        assert (await _rows(db))["#C"]["current_clan_tag"] == "#CLANX"  # clan row ensured first

    async def test_fk_failure_retries_with_null_clan(self, db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        # Skip the clan-row creation so the FK on current_clan_tag really fails.
        monkeypatch.setattr(db, "_ensure_clans_exist", AsyncMock())
        await db.upsert_user_players("UNASSIGNED", "UNASSIGNED", [
            {"player_tag": "#F", "player_name": "F", "current_clan_tag": "#NOSUCHCLAN"},
        ])
        row = (await _rows(db))["#F"]
        assert row["current_clan_tag"] is None


@pytest.mark.integration
class TestDeleteUserPlayers:
    async def test_deletes_only_given_tags_of_that_owner(self, db: Any) -> None:
        await db.save_user("UNASSIGNED", {"display_name": "UNASSIGNED", "players": _pool(5)})
        await db.save_user("42", {"display_name": "Owner", "players": [{"player_tag": "#U1", "player_name": "U1"}]})
        before = await _rows(db)

        await db.delete_user_players("UNASSIGNED", ["#U1", "#U3"])

        after = await _rows(db)
        assert sorted(after) == ["#U0", "#U2", "#U4"]
        assert all(after[t] == before[t] for t in after)
        assert "#U1" in await _rows(db, "42")  # the same tag under another owner stays

    async def test_chunks_beyond_the_parameter_limit(self, db: Any) -> None:
        await db.save_user("UNASSIGNED", {"display_name": "UNASSIGNED", "players": _pool(2000)})
        await db.delete_user_players("UNASSIGNED", [f"#U{i}" for i in range(1950)])
        assert sorted(await _rows(db)) == sorted(f"#U{i}" for i in range(1950, 2000))

    async def test_get_user_player_tags_sync(self, db: Any) -> None:
        await db.save_user("UNASSIGNED", {"display_name": "UNASSIGNED", "players": _pool(3)})
        assert db.get_user_player_tags_sync("UNASSIGNED") == {"#U0", "#U1", "#U2"}
        assert db.get_user_player_tags_sync("nobody") == set()
