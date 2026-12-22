"""War reminders right after a restart, for players in clans no guild tracks (Build 239)."""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any, Dict

import pytest

import clashcontrol.cache_manager as cache_manager_module
from clashcontrol.cache_manager import CacheManager
from clashcontrol.config import CONFIG


def _user(clan: Any, reminders: bool, tag: str, watched: str = "") -> Dict[str, Any]:
    return {
        "notification_settings": {"war_reminders": reminders},
        "players": [{"player_tag": tag, "current_clan_tag": clan}],
        "watched_players": [{"player_tag": watched}] if watched else [],
    }


def _accounts() -> Dict[str, Any]:
    return {
        "1": _user("#REMIND", True, "#P1"),
        "2": _user("#OFF", False, "#P2", watched="#p9"),
        "3": _user(None, True, "#P3"),
        "UNASSIGNED": {
            "notification_settings": {"war_reminders": True},
            "players": [
                {"player_tag": "#P8", "current_clan_tag": "#UNLINKED"},
                {"player_tag": "#P9", "current_clan_tag": "#BUDDY"},
            ],
        },
    }


def test_clans_of_reminder_players() -> None:
    cm = CacheManager()
    cm.user_accounts = _accounts()
    assert cm._clans_of_reminder_players() == {"#REMIND", "#BUDDY"}


def test_startup_loads_rows_for_reminder_clans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_manager_module, "CONFIG", dataclasses.replace(CONFIG, data_dir=str(tmp_path)))
    shard = tmp_path / "temp" / "shard_0"
    shard.mkdir(parents=True)
    start = "<Timestamp time=datetime.datetime(2026, 1, 1, 0, 0) seconds_until=0>"
    cm = CacheManager()
    cm.user_accounts = _accounts()
    cm.clan_name_cache = {}
    for clan in ("TRACKED", "REMIND", "BUDDY", "OFF", "UNLINKED"):
        cm.clan_name_cache[f"#{clan}"] = {"name": clan, "has_active_subscriptions": clan == "TRACKED"}
        (shard / f"{clan}_OPP_202601010000_war_data.json").write_text(json.dumps({
            "state": "in_war", "start_time": start, "end_time": start, "attacks_per_member": 2,
            "clan": {"tag": f"#{clan}", "members": [{"tag": "#M", "name": "m", "attacks": []}]},
            "opponent": {"tag": "#OPP"},
        }), encoding="utf-8")

    cm.load_all_temp_war_stats()

    assert set(cm.temp_war_stats) == {"#TRACKED", "#REMIND", "#BUDDY"}
    assert cm.get_temp_war_stats("#REMIND")["#M"]["Player"] == "m"
    assert set(cm.temp_war_objects) == {"#TRACKED"}  # full payloads: tracked clans only
    assert len(cm.temp_war_metadata) == 5


@pytest.mark.asyncio
async def test_unlinked_players_are_not_reminder_recipients(monkeypatch: pytest.MonkeyPatch) -> None:
    import clashcontrol.discord_health as discord_health
    import clashcontrol.war_notifications as wn

    monkeypatch.setattr(wn, "CONFIG", dataclasses.replace(CONFIG, is_dev_mode=False))
    monkeypatch.setattr(discord_health, "is_discord_available", lambda: True)
    monkeypatch.setattr(wn.CACHE, "user_accounts", _accounts())
    monkeypatch.setattr(wn, "_get_active_wars", lambda: [])
    monkeypatch.setattr(wn, "_get_active_raids", lambda: [])
    for index in ("_notification_player_index", "_notification_watcher_index", "_raid_notification_player_index"):
        monkeypatch.setattr(wn, index, {})

    await wn.check_wars_for_notifications()

    assert wn._notification_player_index == {"P1": "1", "P3": "3"}
    assert wn._notification_watcher_index == {"P9": ["2"]}
