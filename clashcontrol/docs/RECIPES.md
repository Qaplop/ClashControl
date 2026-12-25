# Recipes: how to add common things

Task-specific conventions, moved out of [AGENTS.md](../../AGENTS.md) so the playbook stays short.
AGENTS.md lists the triggers ("Before you add …"); this file has the how. Each recipe names the
tracker item or plan it came from.

## Everyday idioms

- User text → `t('key', user_id=..., guild_id=...)` (Rule 6).
- CoC clan → `await CACHE.coc_clan_cache.get_clan(tag)`; current war →
  `await CACHE.get_current_war_from_api(tag)`; DB → `await CACHE.db_manager.*` (Rules 9, 11).
- War file lifecycle → [WAR_FILE_MANAGEMENT_RULES.md](WAR_FILE_MANAGEMENT_RULES.md).

## Discord text and UI

- **Clickable slash command in text** → `command_mention("registration")`
  (`QBdiscocmdshelper.py`) as a `t()` placeholder, never a hardcoded `` `/cmd` ``. Only slash
  commands (type 1) are in the id map (tracker #0130).
- **Error text for something the server hasn't configured** → say what is missing, then point to
  `/setup`, the one place that shows every configuration problem: append `setup_hint(guild_id)`
  where only admins read it, `member_setup_hint(guild_id)` where members can too;
  `no_member_clan_text(guild_id)` for a server without a member clan (all in
  `QBdiscocmdshelper.py`). Not for public posts to newcomers, who can't run it. A new kind of
  problem also needs a `/setup` check (below).
- **Paging select with "Load more…" entries** → `ui_common.select_page_bounds(offset, total)`; the
  navigation entries count toward the 25-option limit.
- **Tutorial content** → a step in `tutorial.py` `STEPS`; real screens only via `tutorial_flows.py`.
- **New `/setup` check** → a step in `config_audit.STEPS` (cache-only `check` + `detail`; problems
  via `StepDetail.problem`). 📖 [plan](../../plans/implemented/tracker-0151-setup-config-audit.md).

## Guilds, permissions and roles

- **New loop over stored guild config that acts on Discord** → skip absent guilds with
  `is_guild_absent(guild_id)` (`guild_presence.py`); never treat "presence unknown" as absent.
  A new per-guild table must be covered by the 30-day absent-guild purge: an FK to `guild_config`
  with ON DELETE CASCADE, or `purge_guild_rows_sync()` (tracker #0154).
- **New automation that posts or assigns roles** → declare its permissions in
  `bot_permissions.py` and call `warn_missing_permissions(interaction, features={...})` at every
  entry point that enables it (listed in
  `tests/unit/test_bot_permissions.py::TestEntryPointsCallTheCheck`). Warn, never block
  (tracker #0150).
- **Install permissions** → `INSTALL_PERMISSIONS` (`bot_permissions.py`) must match the Developer
  Portal settings of both apps; change both in one step (tracker #0151).
- **A failure that repeats every cycle and only a guild admin can fix** (403, deleted channel) →
  `log_throttled()` naming guild, channel and missing permissions (`describe_channel_for_log()`,
  or `discord_retry(..., channel=, required_perms=)`).
- **Role changes** go through `assign_role_to_member()` / `remove_role_from_member()`, which skip
  roles Discord will refuse. In `_sync_roles_for_user_impl()` role systems only vote; a role any
  system wants is never removed (tracker #0150, #0156).

## Emoji and game updates

- **Custom emoji** → `BotEmojis.X` (`emojis.py`), an application emoji: master art in
  `clashcontrol/icons/`, an `emoji_manifest.json` entry, a `BotEmojis` fallback, then
  `npm run build:emoji` in `activity/client` (commit the WebP). Buttons use `emoji=`.
  📖 [plan](../../plans/implemented/app-emoji-migration.md).
- **New Town Hall level** → bump `MAX_TH_LEVEL` (`constants.py`), add the TH emoji as above
  (`tests/unit/test_emojis.py` fails until complete), check the release notes for new heroes
  (`hero_emoji_map`) and rule changes, verify a real player on DEV.
  📖 [worked example](../../plans/implemented/townhall-19-support.md).
