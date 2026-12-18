"""Clan autocomplete never walks clan_name_cache on the event loop (tracker #0164, Build 233).

clan_name_cache holds every clan the bot ever fetched (~555k on PROD). Walking it per keystroke
stalled the event loop up to 11 s while the leaderboard pass held the GIL. Tracked clans now come
from collect_tracked_clan_tags(); a typed search over all known clans runs in a worker thread.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any, Callable, List

import pytest

os.environ.setdefault("DISCORD_TOKEN", "test-token")

from clashcontrol import QBdiscocmdshelper as helper  # noqa: E402
from clashcontrol.cache_manager import CACHE  # noqa: E402

GID = "777"


@pytest.fixture(autouse=True)
def _state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(CACHE, "server_config", {GID: {"member_clans": ["#MEM"], "member_families": []}})
    monkeypatch.setattr(CACHE, "subscriptions", {GID: {"100": [{"clan_tag": "#SUB", "subscription_type": "attack"},
                                                             {"clan_tag": "#FAM", "subscription_type": "attack"},
                                                             {"clan_tag": "PLAYERREGISTRATION"}]}})
    monkeypatch.setattr(CACHE, "clan_families", {"#FAM": {"name": "Fam", "clans": ["#FC"]}})
    monkeypatch.setattr(CACHE, "guild_guest_clans", {GID: {"#GUEST": {}}})
    monkeypatch.setattr(CACHE, "clan_name_cache", {
        "#SUB": {"name": "Zulu Subscribed"}, "#MEM": {"name": "Alpha Member"}, "#FC": {"name": "Mike FamClan"},
        "#GUEST": {"name": "Guest Clan"}, "#OPP1": {"name": "Opponent One"}, "#OPP2": {"name": "Opponent Two"},
    })


def test_collect_tracked_matches_single_clan_rule() -> None:
    tracked = CACHE.collect_tracked_clan_tags()
    for tag in CACHE.clan_name_cache:
        assert (tag in tracked) == CACHE._calculate_subscription_status(tag), tag  # pyright: ignore[reportPrivateUsage]


def _values(choices: List[Any]) -> List[str]:
    return [c.value for c in choices]


def test_empty_input_offers_tracked_clans_by_name_only() -> None:
    choices = asyncio.run(helper.get_clan_family_autocomplete_choices("", mode="clans_only"))
    assert _values(choices) == ["#MEM", "#GUEST", "#FC", "#SUB"]


@pytest.mark.parametrize("mode, kwargs", [("clans_only", {}), ("guild_first", {"guild_id": GID})])
def test_typed_text_still_finds_untracked_known_clans(mode: str, kwargs: Any) -> None:
    choices = asyncio.run(helper.get_clan_family_autocomplete_choices("opponent", mode=mode, **kwargs))
    assert set(_values(choices)) == {"#OPP1", "#OPP2"}


def test_full_search_runs_in_a_worker_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: List[Callable[..., Any]] = []
    real = asyncio.to_thread

    async def _recording(func: Callable[..., Any], *args: Any, **kw: Any) -> Any:
        calls.append(func)
        return await real(func, *args, **kw)

    monkeypatch.setattr(helper.asyncio, "to_thread", _recording)
    asyncio.run(helper.get_clan_family_autocomplete_choices("", mode="clans_only"))
    assert calls == []  # empty input: tracked clans only, no full walk
    asyncio.run(helper.get_clan_family_autocomplete_choices("two", mode="clans_only"))
    assert calls == [helper._search_known_clans_sync]  # pyright: ignore[reportPrivateUsage]


def test_guild_restricted_fallback_does_not_search_everything() -> None:
    choices = asyncio.run(helper.get_clan_family_autocomplete_choices("opponent", guild_id=GID, mode="subscribed_first"))
    assert _values(choices) == []
