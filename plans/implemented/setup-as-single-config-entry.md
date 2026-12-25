# /clan management without clans, and /setup as the one place for config errors (Build 240)

Follow-up to tracker #0167, test case 4.

## Problem
- `/clan management` stopped with "use /subscribe" on a server without clans, although its panel is where
  the first member clan is added. `/setup` step 3 opens the same panel directly, so it worked there.
- The open panel kept its clan list from when it was opened: after adding the first clan, the other pages
  and Refresh still showed "no clan".
- Buttons that act on the shown clan were clickable without one.
- Messages about missing configuration each named a different place to fix it, or none.

## Solution
- No clan check in the command; `_reload_guild_clans()` on mode switch and Refresh; clan buttons disabled
  without a clan; one shared notice, `no_member_clan_text()`.
- `setup_hint()` (admins) and `member_setup_hint()` (text members can read) end every message about missing
  server configuration. Recipe: `clashcontrol/docs/RECIPES.md`.

## Deliberately unchanged
- Public welcome fallbacks: read by newcomers, who can't run `/setup`; it reports those gaps to admins.
- Missing account links: a user's own step, not server configuration.
- Tracker not configured: bot admin only.
- Validation inside the dialog that fixes the problem, and "enrollment hasn't been started" (workflow).
