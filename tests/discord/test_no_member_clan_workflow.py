# pyright: reportPrivateUsage=false
"""/clan management on a server without clans, and config errors pointing to /setup (Build 240)."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import QBcore
import QBdiscordcmds
import clashcontrol.bot_permissions as bot_permissions
import clashcontrol.QBdiscocmdshelper as helper
import clashcontrol.ui_clan_management as ui_cm
from clashcontrol.cache_manager import CACHE

_CLAN_BUTTONS = {
    "registrations": {"clan_mgmt_link_accounts", "clan_mgmt_unlink_player"},
    "notifications": {"clan_mgmt_clan_notifications", "clan_mgmt_user_notifications", "clan_mgmt_custodians"},
}


@pytest.fixture
def guild(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(CACHE, "server_config", {})
    monkeypatch.setattr(CACHE, "subscriptions", {})
    monkeypatch.setattr(CACHE, "clan_families", {})
    monkeypatch.setattr(CACHE, "app_command_ids", {"setup": "42"})
    g = MagicMock(spec=discord.Guild)
    g.id = 555
    g.name = "New server"
    return g


def _view(guild: Any, mode: str, clans: List[str], tag: str) -> ui_cm.ClanManagementView:
    message: Any = SimpleNamespace(guild=guild, id=1, edit=AsyncMock())
    return ui_cm.ClanManagementView(tag, clans, [], message, mode=mode)


@pytest.mark.asyncio
async def test_command_posts_the_setup_panel_without_any_clan(
    guild: Any, mock_interaction: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 777
    channel.send = AsyncMock(return_value=MagicMock(id=9, components=[1]))
    mock_interaction.channel = channel
    mock_interaction.guild = guild
    mock_interaction.guild_id = guild.id
    mock_interaction.delete_original_response = AsyncMock()
    monkeypatch.setattr(QBdiscordcmds, "_safe_defer", AsyncMock(return_value=True))
    monkeypatch.setattr(bot_permissions, "check_channel_feature", lambda *_a: [])
    monkeypatch.setattr(CACHE, "leaderboard_messages", {})
    monkeypatch.setattr(CACHE, "update_leaderboard_message", AsyncMock(), raising=False)
    monkeypatch.setattr(CACHE, "persist_leaderboard_message", AsyncMock(), raising=False)

    await QBdiscordcmds.clan_management.callback(mock_interaction)  # type: ignore[call-arg]

    channel.send.assert_awaited_once()
    sent = channel.send.await_args.kwargs
    assert sent["view"].mode == "config"
    assert "</setup:42>" in sent["embeds"][0].description


@pytest.mark.asyncio
async def test_config_page_notice_goes_away_with_a_member_clan(guild: Any) -> None:
    embed, *_ = await helper.format_clan_management_message("", guild, mode="config")
    assert helper.no_member_clan_text(guild.id) in (embed.description or "")

    CACHE.server_config["555"] = {"member_clans": ["#CLAN1"]}
    embed, *_ = await helper.format_clan_management_message("#CLAN1", guild, mode="config")
    assert "</setup:42>" not in (embed.description or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", list(_CLAN_BUTTONS))
@pytest.mark.parametrize("tag", ["", "#CLAN1"])
async def test_clan_buttons_need_a_clan(guild: Any, mode: str, tag: str) -> None:
    view = _view(guild, mode, [tag] if tag else [], tag)
    buttons = {c.custom_id: c.disabled for c in view.children if isinstance(c, discord.ui.Button)}
    assert {buttons[i] for i in _CLAN_BUTTONS[mode]} == {not tag}


@pytest.mark.asyncio
async def test_reload_picks_up_an_added_clan_and_drops_a_removed_one(
    guild: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(CACHE.clan_name_cache, "#A", {"name": "Zulu"})
    monkeypatch.setitem(CACHE.clan_name_cache, "#B", {"name": "Alpha"})
    view = _view(guild, "config", [], "")

    CACHE.server_config["555"] = {"member_clans": ["#A", "#B"]}
    view._reload_guild_clans(guild)
    assert sorted(view.guild_clans) == ["#A", "#B"]
    assert view.clan_tag == "#B"  # first by name

    CACHE.server_config["555"] = {"member_clans": ["#A"]}
    view._reload_guild_clans(guild)
    assert view.clan_tag == "#A"

    CACHE.server_config["555"] = {}
    view._reload_guild_clans(guild)
    assert (view.guild_clans, view.clan_tag) == ([], "")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["_on_mode_select", "_on_refresh"])
async def test_open_panel_shows_a_clan_added_meanwhile(
    guild: Any, mock_interaction: Any, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """Regression: both kept the empty list from when the panel was opened."""
    shown = AsyncMock(return_value=(discord.Embed(), None, [], []))
    monkeypatch.setattr(helper, "format_clan_management_message", shown)
    monkeypatch.setattr(ui_cm, "format_clan_management_message", shown, raising=False)
    monkeypatch.setattr(CACHE, "coc_clan_cache", SimpleNamespace(
        invalidate=lambda _t: None, get_clan=AsyncMock(), cache={}))
    view = _view(guild, "registrations" if action == "_on_refresh" else "config", [], "")
    monkeypatch.setattr(view, "_check_admin_permission", AsyncMock(return_value=True))
    CACHE.server_config["555"] = {"member_clans": ["#A"]}
    mock_interaction.guild = guild
    mock_interaction.guild_id = guild.id
    mock_interaction.data = {"values": ["registrations"]}

    await getattr(view, action)(mock_interaction)

    assert shown.await_args is not None and shown.await_args.args[0] == "#A"
    new_view = view.sent_message.edit.await_args.kwargs["view"]  # type: ignore[attr-defined]
    assert new_view.clan_tag == "#A"


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["channel_war_notifications_enabled", "channel_raid_notifications_enabled"])
async def test_enabling_reminders_without_a_channel_points_to_setup(
    guild: Any, mock_interaction: Any, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    view = _view(guild, "config", [], "")
    monkeypatch.setattr(view, "_check_admin_permission", AsyncMock(return_value=True))
    mock_interaction.guild = guild
    callback = view._on_toggle_raid_notifications if "raid" in flag else view._on_toggle_channel_notifications
    await callback(mock_interaction)
    assert "</setup:42>" in mock_interaction.followup.send.await_args.args[0]


def test_permission_errors_point_to_setup_only_on_a_server(guild: Any) -> None:
    assert "</setup:42>" in QBcore._setup_hint_line(SimpleNamespace(guild_id=555))  # type: ignore[arg-type]
    assert QBcore._setup_hint_line(SimpleNamespace(guild_id=None)) == ""  # type: ignore[arg-type]
