"""Tests for clashcontrol/emojis.py's CDN-URL helpers (added for the CWL "Manage Enrollment" board,
which renders TH icons in plain HTML and so can't use Discord's native <:name:id> emoji markup)."""
from __future__ import annotations

from clashcontrol.emojis import BotEmojis, emoji_cdn_url, th_icon_url


def test_emoji_cdn_url_extracts_id_from_custom_emoji_string():
    assert emoji_cdn_url(BotEmojis.TH15) == "https://cdn.discordapp.com/emojis/1470128241271640075.png"


def test_emoji_cdn_url_returns_none_for_plain_unicode_emoji():
    assert emoji_cdn_url("⭐") is None


def test_emoji_cdn_url_returns_none_for_garbage_input():
    assert emoji_cdn_url("not an emoji") is None


def test_th_icon_url_resolves_known_level():
    assert th_icon_url(15) == emoji_cdn_url(BotEmojis.TH15)


def test_th_icon_url_returns_none_for_unknown_level():
    assert th_icon_url(99) is None


def test_th19_icon_url_follows_emoji_constant():
    # TH19 has no guild emoji: until the application emoji resolves, there is no CDN URL.
    assert BotEmojis.TH19
    assert th_icon_url(19) == emoji_cdn_url(BotEmojis.TH19)


def test_every_th_level_up_to_max_has_emoji_and_manifest_entry():
    """Guard: bumping MAX_TH_LEVEL fails CI until the new TH emoji (manifest, BotEmojis, art, WebP) exists."""
    import json
    from pathlib import Path

    from clashcontrol.constants import MAX_TH_LEVEL

    icons = Path(__file__).resolve().parents[2] / "clashcontrol" / "icons"
    manifest = {e["attr"]: e for e in json.loads((icons / "emoji_manifest.json").read_text(encoding="utf-8"))}
    for lvl in range(1, MAX_TH_LEVEL + 1):
        attr = f"TH{lvl:02d}"
        assert hasattr(BotEmojis, attr), f"BotEmojis.{attr} missing"
        assert attr in manifest, f"{attr} missing from emoji_manifest.json"
        assert (icons / manifest[attr]["source"]).is_file(), f"master art for {attr} missing"
        assert (icons / "emoji" / f"{attr}.webp").is_file(), f"run `npm run build:emoji` for {attr}"
    assert not hasattr(BotEmojis, f"TH{MAX_TH_LEVEL + 1:02d}")
