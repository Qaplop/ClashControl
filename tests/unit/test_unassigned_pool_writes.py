"""The UNASSIGNED pool is written row by row, never rewritten whole (tracker #0166)."""
from __future__ import annotations

import logging
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest


def _member(tag: str, th: int = 15, role_name: str = "member") -> MagicMock:
    m = MagicMock()
    m.tag = tag
    m.name = tag
    m.town_hall = th
    m.role = MagicMock()
    m.role.name = role_name
    return m


def _cache_manager(accounts: Dict[str, Any]) -> MagicMock:
    cm = MagicMock()
    cm.persist_user = AsyncMock()
    cm.persist_players = AsyncMock()
    cm.db_manager = None
    cm.user_accounts = accounts
    return cm


class TestUpdateCycle:
    @pytest.mark.asyncio
    async def test_role_only_change_is_not_persisted(self) -> None:
        """coc_role has no DB column; after a restart every role differs from None, which used to
        trigger one full pool save per tracked clan."""
        from clashcontrol.coc_cache import CoCClanCache

        player = {"player_tag": "#P1", "player_name": "#P1", "th_level": 15,
                  "current_clan_tag": "#CLAN1", "coc_role": None}
        cm = _cache_manager({"UNASSIGNED": {"players": [player]}, "100": {"players": [dict(player, player_tag="#P2", player_name="#P2")]}})
        clan = MagicMock()
        clan.tag = "#CLAN1"
        clan.members = [_member("#P1", role_name="elder"), _member("#P2", role_name="leader")]

        await CoCClanCache().update_player_info_in_user_accounts(clan, cm)

        assert player["coc_role"] == "elder"  # memory still updated for role sync
        assert cm.user_accounts["100"]["players"][0]["coc_role"] == "leader"
        cm.persist_players.assert_not_awaited()
        cm.persist_user.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_new_and_changed_pool_players_go_out_in_one_targeted_write(self) -> None:
        from clashcontrol.coc_cache import CoCClanCache

        known = {"player_tag": "#P1", "player_name": "#P1", "th_level": 14, "current_clan_tag": "#CLAN1"}
        cm = _cache_manager({"UNASSIGNED": {"players": [known]}})
        clan = MagicMock()
        clan.tag = "#CLAN1"
        clan.members = [_member("#P1", th=15), _member("#NEW", th=12)]

        await CoCClanCache().update_player_info_in_user_accounts(clan, cm)

        cm.persist_user.assert_not_awaited()
        cm.persist_players.assert_awaited_once()
        owner, written = cm.persist_players.await_args.args
        assert owner == "UNASSIGNED"
        assert [p["player_tag"] for p in written] == ["#P1", "#NEW"]
        assert written[0] is known  # the CACHE dict itself, not a copy


def _real_cache_manager(monkeypatch: pytest.MonkeyPatch, accounts: Dict[str, Any]) -> Any:
    from clashcontrol.cache_manager import CacheManager

    cm = CacheManager()
    cm.user_accounts = accounts
    cm.users_loaded = True
    cm.db_manager = MagicMock()
    cm.db_manager.upsert_user_players = AsyncMock()
    cm.db_manager.delete_user_players = AsyncMock()
    cm.db_manager.save_user = AsyncMock()
    return cm


class TestCacheManagerWrites:
    @pytest.mark.asyncio
    async def test_refuses_before_users_loaded(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cm = _real_cache_manager(monkeypatch, {})
        cm.users_loaded = False
        with pytest.raises(RuntimeError):
            await cm.persist_players("UNASSIGNED", [{"player_tag": "#P1"}])
        with pytest.raises(RuntimeError):
            await cm.remove_persisted_players("UNASSIGNED", ["#P1"])
        cm.db_manager.upsert_user_players.assert_not_awaited()
        cm.db_manager.delete_user_players.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_writes_and_counts_pool_writes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        players: List[Dict[str, Any]] = [{"player_tag": "#P1"}, {"player_tag": "#P2"}]
        cm = _real_cache_manager(monkeypatch, {"UNASSIGNED": {"display_name": "UNASSIGNED", "players": players}})

        await cm.persist_players("UNASSIGNED", players)
        await cm.remove_persisted_players("UNASSIGNED", ["#P9"])
        await cm.persist_user("UNASSIGNED")

        cm.db_manager.upsert_user_players.assert_awaited_once_with("UNASSIGNED", "UNASSIGNED", players)
        cm.db_manager.delete_user_players.assert_awaited_once_with("UNASSIGNED", ["#P9"])
        stats = cm.take_pool_write_stats()
        assert (stats["full"], stats["targeted"], stats["rows"]) == (1, 2, 3)
        assert cm.take_pool_write_stats()["targeted"] == 0  # reset on read

    @pytest.mark.asyncio
    async def test_other_owners_are_not_counted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cm = _real_cache_manager(monkeypatch, {"42": {"display_name": "X", "players": []}})
        await cm.persist_players("42", [{"player_tag": "#P1"}])
        assert cm.take_pool_write_stats()["targeted"] == 0

    @pytest.mark.asyncio
    async def test_drift_check_reports_both_directions(self, monkeypatch: pytest.MonkeyPatch,
                                                       caplog: pytest.LogCaptureFixture) -> None:
        cm = _real_cache_manager(monkeypatch, {"UNASSIGNED": {"players": [{"player_tag": "#A"}, {"player_tag": "#B"}]}})
        cm.db_manager.get_user_player_tags_sync = MagicMock(return_value={"#B", "#C"})
        with caplog.at_level(logging.INFO):
            assert await cm.check_unassigned_pool_drift() == (1, 1)
        assert any("[POOL-DRIFT]" in r.message and r.levelno == logging.WARNING for r in caplog.records)

    @pytest.mark.asyncio
    async def test_drift_check_consistent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cm = _real_cache_manager(monkeypatch, {"UNASSIGNED": {"players": [{"player_tag": "#A"}]}})
        cm.db_manager.get_user_player_tags_sync = MagicMock(return_value={"#A"})
        assert await cm.check_unassigned_pool_drift() == (0, 0)


class TestCommandPaths:
    @pytest.mark.asyncio
    async def test_restore_writes_new_owner_first_then_deletes_only_that_pool_row(
            self, monkeypatch: pytest.MonkeyPatch) -> None:
        from clashcontrol.QBdiscocmdshelper import restore_player_from_unassigned

        calls = MagicMock()
        cache = MagicMock()
        cache.user_accounts = {
            "U1": {"display_name": "User1", "players": []},
            "UNASSIGNED": {"display_name": "UNASSIGNED", "players": [
                {"player_tag": "#P1", "player_name": "One"}, {"player_tag": "#P2", "player_name": "Two"}]},
        }
        cache.persist_user = AsyncMock(side_effect=lambda uid: calls.persist_user(uid))
        cache.remove_persisted_players = AsyncMock(side_effect=lambda uid, tags: calls.remove(uid, tags))
        cache.delete_user_account = AsyncMock()
        monkeypatch.setattr("clashcontrol.QBdiscocmdshelper.CACHE", cache)

        restored, _data, _msg = await restore_player_from_unassigned(cache.user_accounts["U1"], "#P1", "User1")

        assert restored is True
        assert [c[0] for c in calls.mock_calls] == ["persist_user", "remove"]
        assert calls.mock_calls[1].args == ("UNASSIGNED", ["#P1"])
        cache.delete_user_account.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unlink_writes_pool_row_before_the_user(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from clashcontrol.QBdiscocmdshelper import unlink_player

        calls = MagicMock()
        cache = MagicMock()
        cache.user_accounts = {"U1": {"players": [{"player_tag": "#P1", "is_primary": True}]}}
        cache.persist_user = AsyncMock(side_effect=lambda uid: calls.persist_user(uid))
        cache.persist_players = AsyncMock(side_effect=lambda uid, players: calls.persist_players(uid, players))
        monkeypatch.setattr("clashcontrol.QBdiscocmdshelper.CACHE", cache)

        assert await unlink_player("U1", "#P1") is True
        assert [c[0] for c in calls.mock_calls] == ["persist_players", "persist_user"]
        assert calls.mock_calls[0].args[0] == "UNASSIGNED"
        assert [p["player_tag"] for p in calls.mock_calls[0].args[1]] == ["#P1"]
