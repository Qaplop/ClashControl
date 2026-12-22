"""CWL overview DB reads off the event loop; clan panel in a guild without clans (Build 238)."""
from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.mark.asyncio
async def test_cwl_archive_overview_reads_the_db_in_a_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    import QBhelperfunctions as hf

    threads: List[int] = []

    def _read(clan_tag: str, is_cwl: bool = False) -> List[Dict[str, Any]]:
        threads.append(threading.get_ident())
        return []

    monkeypatch.setattr(hf.CACHE, "db_manager", SimpleNamespace(
        is_latest_cwl_season_ended_sync=lambda _tag: True, get_war_summaries_sync=_read,
    ))
    assert await hf.generate_cwlinfo_embeds("#CLAN1") == []
    assert len(threads) == 1
    assert threads[0] != threading.get_ident()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["notifications", "registrations"])
@pytest.mark.parametrize("clan_tag", ["", None])
async def test_clan_panel_without_clans_makes_no_api_call(
    monkeypatch: pytest.MonkeyPatch, mode: str, clan_tag: Any
) -> None:
    import clashcontrol.QBdiscocmdshelper as helper
    from clashcontrol.cache_manager import CACHE
    from clashcontrol.i18n import t

    get_clan = AsyncMock()
    monkeypatch.setattr(CACHE, "coc_clan_cache", SimpleNamespace(get_clan=get_clan, cache={}))
    monkeypatch.setattr(CACHE, "server_config", {})
    player_list = AsyncMock()
    monkeypatch.setattr(helper, "get_player_list", player_list)
    guild = MagicMock()
    guild.id = 1

    embed, second, linked, unlinked = await helper.format_clan_management_message(clan_tag, guild, mode=mode)

    get_clan.assert_not_awaited()
    player_list.assert_not_awaited()
    assert t("cwl.management.coordinators_no_clans", guild_id=1) in (embed.description or "")
    assert (second, linked, unlinked) == (None, [], [])
