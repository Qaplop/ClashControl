# CWL Roster Planning

**Status: shipped, in production use.** ClashControl owns the whole CWL roster workflow end to end —
pick participating clans → open sign-ups → drag-and-drop assignment on a Discord Activity board →
announce the roster with a DM to every player → automatic detection of when CWL actually starts
in-game → per-clan roster freeze → switch-verification alarms. This document describes the
**current implementation**, not its history. For the day-by-day design evolution (superseded
approaches, live-testing incidents, why particular bugs happened), see [changelog.txt](../../changelog.txt) and
[AGENTS.md](../../AGENTS.md)'s Pitfalls Cookbook — this file is reference documentation for
what exists today, kept current per Cardinal Rule 15 ("a stale doc is a bug").

Two companion plans carry implementation detail this document summarizes rather than repeats:
- [plans/implemented/cwl-personal-hub.md](../../plans/implemented/cwl-personal-hub.md) — the player-facing preferences surface (`/cwl
  preferences`), fully shipped.
- [plans/implemented/cwl-phase-model-and-war-phase.md](../../plans/implemented/cwl-phase-model-and-war-phase.md) — the four-phase model, war detection, roster freeze,
  and batched update DMs (2026-08-30), fully shipped; kept separately for its slice-by-slice
  build record.

---

## 1. Data model

All CWL tables live in the **hot DB only** (`clashcontrol/db_manager.py`'s schema-creation block,
alongside `clans`/`clan_families`) — no history-DB mirroring. This is short-lived per-season
operational data; deletion (via the per-guild retention policy, §11) is the intended lifecycle
mechanism, not archival.

### `cwl_events` — one row per guild × season
```
id, guild_id, cwl_season, status, signup_deadline_at, template_season,
created_by_discord_id, created_at, updated_at
UNIQUE (guild_id, cwl_season)
```
`status` is the guild-level phase driver: `draft → signup_open → announced → war` (+`cancelled`).
There is no `finalized` status — an earlier design had one, but the native-Discord "Finalize"
screen that would have set it was superseded by the Activity board (§6), so it was retired rather
than left dead. Every transition has exactly one writer (see §3).

### `cwl_event_clans` — participating clans for one event
```
id, event_id, clan_tag, target_league_rank, roster_size, tier_order, cwl_start_at,
participating, locked_at, coordinator_reminder_sent_at, created_at
UNIQUE (event_id, clan_tag)
```
- `participating` — unchecking a clan must never delete its row (that would lose
  `roster_size`/`cwl_start_at`/`target_league_rank` on every toggle), so participation is this
  explicit column, never "row exists."
- `cwl_start_at` — per **clan**, not per event: clans in the same family start CWL at different
  times, since starting is a manual in-game action. Always inside its own season's window
  (`{season}-01T08:00Z` to +48h, the Activity picker's clamp). Any writer that derives a start
  time from another season (the season carry-over) must pass it through
  `cwl_start_at_for_season()` (`clashcontrol/constants.py`), which keeps the time of day and moves
  the date. It works on the guild's LOCAL wall-clock time (`guild_config.timezone_name`, passed as
  the third argument), not the UTC offset: the stored value is a UTC instant, so a plain UTC
  carry-over moved "18:15" to "17:15" when daylight saving changed between two seasons (EU,
  2026-10 -> 2026-11). Admins expect the clock time to stay. Copying the raw value carried "2026-09-01T16:15Z" into the 2026-10 event, so the
  roster DMs named last month's date and the switch alarms fired at once (tracker #0145). A
  startup repair (`_repair_cwl_start_times_outside_season`) fixes any stored value outside its
  season for clans that haven't started yet.
- `locked_at` — set once, never cleared, the moment this clan's CWL is observed to have actually
  started in-game (§10). Every freeze guard and the War-phase indicator key off this column alone.
- `coordinator_reminder_sent_at` — one-shot dedup for the 30-minutes-before roster status report
  to this clan's coordinators (§10).

### `cwl_signups` — one row per player per event
```
id, event_id, player_tag, player_name, dmed_discord_id, preferred_league_rank, source, status,
responded_at, created_at, origin_shared_clan_id
UNIQUE (event_id, player_tag)
```
- `dmed_discord_id` — who this event's enrollment DM went to. A **historical fact**, not an
  ownership field — never read as "who owns this account" (an account can be re-linked after the
  DM was sent). Live ownership always comes from `user_players` via `get_player_links_sync()`.
- `status` — `pending | confirmed | declined | auto_confirmed | passive | auto_passive`
  (`withdrawn` is legacy, no longer written). `auto_confirmed` is seeded by a standing opt-in
  preference (§9 of [cwl-personal-hub.md](../../plans/implemented/cwl-personal-hub.md)) and is distinguished from a genuine response everywhere
  it's read. `passive`/`auto_passive` are tracker #0114's "Ersatzbank"/Bench pair — the player is
  on the roster for the season rewards or as a backup without attacking regularly; `auto_passive`
  is its standing-preference twin (`user_players.cwl_permanent_bench`). Whether the option may be
  OFFERED is decided per person by `cwl_bench_enabled_for()` (guild_config.cwl_signup_mode is
  'extended', or the player is on a server where it is); the status itself is never rewritten per
  guild — every screen shows the real answer.
- `origin_shared_clan_id` — tags a local row created when a foreign shared-clan member is
  cross-assigned into one of this guild's own private clans, so it can be purged if the real
  owning guild later reassigns that player (see §7's cross-guild section).

### `cwl_assignments` — the player → clan placement for one event
```
id, event_id, player_tag, assigned_clan_tag, suggested_clan_tag, assignment_source, score,
score_breakdown_json, locked, notified, notified_clan_tag, switched_at, alarm_stage_sent,
updated_at
UNIQUE (event_id, player_tag)
```
"Unassigned" = no row (the column is `NOT NULL`), never a nullable value. `suggested_clan_tag`,
`score`, `score_breakdown_json` are **dead columns** — an earlier design had an algorithmic
scoring engine write them; it was superseded by human drag-and-drop (§7) and never built.
- `notified` / `notified_clan_tag` — written together as one fact ("we told them they play for
  X"), exclusively by the roster-announcement sender (§8). This pairing is what makes a later
  move *detectable*: "pending update" is derived by comparing `assigned_clan_tag` against
  `notified_clan_tag`, not by queuing anything (§9).
- `switched_at` / `alarm_stage_sent` — War-phase switch-verification state (§10).

### Cross-guild shared clans

A real-world clan can only actually play CWL for one roster, but nothing stops two independent
guilds each configuring the same `clan_tag` for the same season. Three dedicated tables
reconcile that, deliberately **not** by redirecting `cwl_signups`/`cwl_assignments`/
`cwl_event_clans` themselves (those stay scoped to one guild's whole event — redirecting
per-player inside them would mean every write path branches on "which clan is this," and a bug
there could leak a different guild's private roster data):

**`cwl_shared_clans`** — `id, clan_tag, cwl_season, owner_guild_id, owner_event_id,
owner_resolution_method, owner_resolved_at, created_at, updated_at`, `UNIQUE(clan_tag,
cwl_season)`. Ownership resolves by whoever holds the clan's real in-game Leader/Co-Leader rank
(verified beats unverified, Leader beats Co-Leader), falling back to whichever guild claimed it
first if nobody resolvable is found.

**`cwl_shared_clan_guilds`** — membership list, one row per attached guild.

**`cwl_shared_clan_players`** — the shared roster itself, `UNIQUE(shared_clan_id, player_tag)`,
visible identically from every attached guild's board. Carries the same
`notified`/`notified_clan_tag`/`switched_at`/`alarm_stage_sent` columns as `cwl_assignments`, plus:
```
status, assigned, dmed_discord_id, source, added_by_guild_id, responded_at, updated_at
```
`status` and `assigned` are **structurally independent columns**, each with its own single-purpose
writer whose `UPDATE` clause cannot mention the other. The original design conflated them ("one
clan per row, so `status='confirmed'` IS the assignment") — which meant every auto-assigned
placement had to fake a confirmation just to achieve placement, silently destroying whatever the
player's real response actually was. `status` (the player's genuine response) is written only by
`set_cwl_shared_clan_player_status_sync`; `assigned` (are they placed in *this* clan's column) only
by `set_cwl_shared_clan_player_assignment_sync`. This split is documented as a general lesson in
[AGENTS.md](../../AGENTS.md)'s pitfall list: never let two logically-different facts share one
column just to avoid a second one.

### `cwl_locked_clan_members` — the roster a clan actually locked with

```
id, cwl_season, clan_tag, player_tag, player_name, source, created_at
UNIQUE (cwl_season, clan_tag, player_tag)
```
Snapshotted **once**, the instant a clan's lock is first detected (§10), because it cannot be
reconstructed afterward — live clan membership drifts as people leave. `source` is
`league_group` (the authoritative CoC league-group roster) or `live_membership` (fallback if that
call fails). Keyed by `(cwl_season, clan_tag)`, not by event — a lock is a real-world fact about
the clan, shared by every guild that configured it, same model as `cwl_shared_clans`. This is the
one permitted exception to the roster freeze: a player in this set may still be placed into the
locked clan even during War phase, because doing so records reality rather than changing it.

### `cwl_dropped_notified_players` — tombstone for a removed, already-announced player

```
id, event_id, player_tag, player_name, notified_clan_tag, created_at
UNIQUE (event_id, player_tag)
```
Every other "pending update" case is derivable by comparing live state against
`notified_clan_tag` — but unassigning a player **deletes** their `cwl_assignments` row, so the
fact that they're owed a "you're no longer on the roster" DM would vanish with it. This table is
that fact's only home. Cleared when the player is re-assigned (nothing to apologize for) or once
the removal DM actually goes out.

### `cwl_player_season_status` — global, cross-guild player truth

```
id, player_tag, cwl_season, player_name, dmed_discord_id, dm_sent, dm_sent_at,
dm_sent_via_event_id, dm_sent_via_guild_id, dm_sent_via_message_id, dm_sent_via_channel_id,
status, responded_at, responded_via_event_id, responded_via_guild_id, created_at, updated_at
UNIQUE (player_tag, cwl_season)
```
One row per real-world player per season, independent of which guild(s) currently pool them —
`cwl_signups.status`/`cwl_shared_clan_players.status` are read-optimized **mirrors** of this, not
independent truths. Two facts, two exclusive writers, same non-conflation discipline as above:
`dm_sent` (has *any* guild already invited this player this season — survives a guest being
removed and re-added) written only by `mark_cwl_player_dm_sent_sync`; `status`/`responded_at` (the
player's genuine response, fanned out to every guild's local mirror by
`propagate_cwl_player_response()`) written only by `set_cwl_player_response_status_sync`.

### `cwl_clan_coordinators` — standing per-clan leadership

```
id, guild_id, clan_tag, discord_user_id
UNIQUE (guild_id, clan_tag, discord_user_id)
```
Not season-scoped — carries forward automatically every CWL month. A distinct concept from
war-notification custodians (a different existing feature): coordinators exist specifically for
CWL roster-fill/switch reporting (§10) and, since 2026-08-30, for the third permission tier (§2).

**What a coordinator *is*** (tracker #0085): the person who **starts the CWL in-game** for that
clan and owns it for the season — so they must be Leader or Co-Leader *in the game*, not merely on
Discord. Stated on the Manage CWL Coordinators screen and in the CWL help, because the original
complaint was that coordinators were never told they were coordinators or what it meant.

**Notification** (#0085): the config screen's "Notify CWL Coordinators" button DMs everyone whose
status changed since the last press — added people get the explanation above, removed people a
short notice. Deltas are captured in `_on_save` (the only moment the previous persisted state is
still knowable) and accumulate across clans, so one press covers a whole reshuffle; an
add-then-remove round-trip cancels out rather than sending a contradictory pair.

**Linked Discord role** (#0086/#0088): `guild_config.cwl_coordinator_role_id` optionally links an
**existing** guild role — typically the one already gating a server's coordinator channels. The bot
never creates or deletes it, unlike the `coc_role_*` family;
`guild_role_manager.sync_cwl_coordinator_role()` only reconciles membership against the **union of
`cwl_clan_coordinators` across every clan**, so losing one clan never strips the role from someone
still coordinating another. Deliberately *not* wired into `sync_roles_for_user()`'s per-member hot
path — that would let any ordinary member sync strip the role from everyone whenever the CWL config
happened to be unloaded. The accepted cost: a coordinator who leaves and rejoins the guild doesn't
regain the role until the coordinator (or role) config is saved again.

**Per-clan roles** (#0092): `guild_config.cwl_coordinator_role_mode` switches between `'single'`
(the paragraph above, default) and `'per_clan'`, where each clan links its own existing role in
`cwl_clan_coordinator_roles` (e.g. "CWL Koordinator StayMad" gating `#cwl-staymad`). Someone
coordinating several clans holds each of those clans' roles. Both modes are reduced by
`guild_role_manager.cwl_coordinator_role_targets()` to `role_id -> user ids` and reconciled by the
same loop; two clans linked to the *same* role union their coordinators, preserving the
never-strip-while-still-covered rule. Roles not linked in the active mode (after a mode switch or a
Clear) are left untouched — unlinking means "stop syncing", never "revoke". The config screen keeps
mode, single role and every clan's link in one working copy saved together.

### Extensions to existing tables

`user_players` gains four standing, per-CoC-account preferences (not per Discord user — a member
with several accounts may want different defaults per account):
```
cwl_permanent_optout, cwl_default_preferred_league_rank, cwl_permanent_optin,
cwl_optout_send_dm_anyway
```
Full semantics in [plans/implemented/cwl-personal-hub.md](../../plans/implemented/cwl-personal-hub.md).

`guild_config` gains two anchored-message triplets (channel/message/enabled/last-bump, mirroring
the registration message's own tracking) — one for the admin-facing **CWL Management Hub**, one
for the player-facing **Personal CWL Hub** (`cwl_management_*` / `cwl_player_hub_*`) — plus
`cwl_retention_months`, `cwl_selected_season`, `cwl_enrollment_include_all_linked_accounts`
(§7's account-wide pool toggle), and `cwl_coordinator_role_id` (the linked coordinator role, §1).

---

## 2. Permission tiers

Three tiers, checked independently on both the Discord side and the web bridge (defense in depth
— the bridge never trusts a Discord-side gate alone):

1. **Guild admin** (Administrator permission or the configured bot admin) — every CWL action.
2. **Leader / Co-Leader** — whoever currently holds the guild's `coc_role_leader_id` /
   `coc_role_coleader_id` Discord role (the existing CoC-rank auto-role feature, one shared pair
   per guild). Grants the Manage Teams board only, not the settings/season-management actions.
3. **CWL Coordinator** (added 2026-08-30) — a standing coordinator (`cwl_clan_coordinators`) of
   **any clan currently participating in the guild's selected season**. Also grants the Manage
   Teams board, scoped the same way tier 2 is. Deliberately season-scoped even though the
   coordinator config itself is standing: a coordinator of a clan sitting out this season has no
   business on this season's board. Resolved by `is_cwl_coordinator_for_current_season()`
   (`QBdiscocmdshelper_cwl.py`).

Implementation: `check_admin_permissions()` / `check_admin_or_leader_permission()`
(`QBdiscocmdshelper.py`) on the Discord side, `_resolve_admin()` / `_resolve_admin_or_leader()`
(`web_bridge.py`) on the bridge side — the latter independently re-derives every tier rather than
trusting the Discord-side check that gated the original button click.

---

## 3. Phase model

Four phases — **Setup → Enrollment → Preparation → War** — derived in exactly one place,
`resolve_cwl_phase(event, clans)` (`QBdiscocmdshelper_cwl.py`), so the step indicator, every
button's gating, and the freeze guards can never disagree about where a guild is:

| Phase | `cwl_events.status` | Entered by |
| --- | --- | --- |
| 1 Setup | `draft` | "Start New Season" |
| 2 Enrollment | `signup_open` | "Start Enrollment" |
| 3 Preparation | `announced` | "Start Preparation" (§8) |
| 4 War | `war` (or *any* participating clan `locked_at`) | Automatic, first clan lock (§10) |

Phase 4 is derived from **either** signal deliberately: the sweep that flips `status` to `'war'`
runs once per cycle, so there's a window where a clan is demonstrably locked before the event row
catches up — the indicator must show reality, not lag behind it.

A step indicator renders at the top of the CWL Management embed (shared by both entry points,
§4) — `✅ done  ──  🔵 **current**  ──  ⚪ upcoming`, four steps joined by connectors. The War
step carries its clan count, `War (2/8 started)`, because a guild reaches War the moment its
*first* clan starts while the rest may still be in Preparation — a bare "War" would misleadingly
imply the whole family is running.

---

## 4. Admin surfaces

**Two entry points, one shared implementation.** Beyond the `cwl_settings`/`cwl_management` modes
inside the existing `/clan management` command's mode dropdown (`ClanManagementView`,
`ui_clan_management.py`), there's a dedicated, permanently-anchored **CWL Management Hub**
message — its own configurable channel, own tracked message, reposted like the registration
message — because season prep is a recurring, multi-day workflow that benefits from persistent
visibility. The embed-building and button-adding logic (`format_clan_management_cwl_settings()` /
`format_clan_management_cwl_management()` / `add_cwl_management_components()`,
`QBdiscocmdshelper_cwl.py` + `ui_cwl_roster.py`) is written **once** and called from both shells —
this is the standing "shared content layer" invariant the feature has held since Phase 1, and
every later addition (the step indicator, the "Still Missing" section, coordinator access) went
through it rather than being special-cased per shell.

`cwl_settings` (rarely touched) holds: the two Hub channels, retention months, the CWL Coordinators
manager, the account-wide-pool-expansion toggle, and the linked **CWL Coordinator Role** (§1) —
each with its current value shown in the embed, not just a button to change it.

`cwl_management` (the season-by-season operational screen) holds the season select, and a row of
action buttons whose visibility/label is entirely phase-driven:

- **Configure Participating Clans** — always available regardless of phase (clans change plans
  last-minute even after enrollment starts); opens the Activity board's clan-config screen.
- **Manage CWL Coordinators** — standing config, never gated on season status.
- **Start Enrollment / Manage Teams** — one dynamically-labeled button in the same slot:
  "Start Enrollment" while `draft`, "Manage Teams" (opens the Activity's Teams Management
  board) from `signup_open` onward.
- **Delete Season** — disabled once any participating clan has locked (§10) — an in-game CWL is
  running against that roster.
- **Start New Season** (called "Add New Season" until 2026-09-23; older records use that name) — shown only when the current CWL month has no event yet (omitted entirely,
  not disabled, once it would be a no-op for the rest of the month).
- **Notify New Pool Members** / **Remind Pending** / **Start Preparation** (or **Send Roster
  Updates** once something is pending) — row 4, each shown only when it would actually do
  something; see §6, §6, §8/§9 respectively.

**Button labels vs. function names.** The phase-3 button reads **"Start Preparation"** (tracker
#0082) while the function behind it is `announce_cwl_rosters()`, and the i18n key is still
`button_announce_rosters` — the phase name says *where you are*, the old name survives in code
because renaming a shipped i18n key churns both translation files for nothing. Likewise
**"Manage Teams"** is served by `button_manage_assignment`. Don't "fix" either mismatch by
renaming the key; the label is the thing users see and it is already correct.

**Help** (tracker #0080) — a ❓ button on the Hub's first row, beside Settings / Season Management /
Refresh. Opens an ephemeral two-layer `CwlHelpView`: a compact four-phase overview, toggling to a
step-by-step breakdown that names the actual buttons above. Deliberately a *fresh ephemeral
message* rather than a fourth Hub mode — it is documentation, so it must not replace whichever
screen the admin currently has open.

---

## 5. Setup phase

**Season creation** ("Start New Season") defaults to carrying over the previous season's
`cwl_event_clans` — but "participating" is derived from **real war history** (which family clans
actually have an `is_cwl=1` war for the prior season), not from whatever the admin last happened
to toggle. A guild with no prior CWL history at all (or whose prior season was also empty)
auto-enables every family clan instead of handing the admin a blank slate. A clan newly added to
the family (no prior row) infers its `target_league_rank` from its most recent
`cwl_league_groups.league_rank`.

**Configure Participating Clans** is a Discord Activity screen (`activity/client`,
[CWL_CLAN_CONFIG_ACTIVITY_PLAN.md](../../plans/implemented/CWL_CLAN_CONFIG_ACTIVITY_PLAN.md)) — a table of the guild's clan family plus any guest clans,
each row editable for tier (CoC-defined, read-only), roster size (5/15/30 preset), start time, and
the participating checkbox. **Guests**: an admin can search and add a clan tracked *anywhere* by
the bot (not just this guild's family) or an individual player, via one unified fuzzy search
(`_search_cwl_guests()`, `web_bridge.py`) supporting `@name`/`#tag` prefixes. A guest clan becomes
a full board column with its whole live roster; a guest player is a plain `cwl_signups` row
(`source='guest_invite'`) with no membership requirement. Adding a clan already claimed by another
guild triggers the cross-guild sharing flow above rather than creating a second independent
record.

**Guest clans persist past their season** (2026-09-22, [plans/implemented/cwl-guest-clan-persistence.md](../../plans/implemented/cwl-guest-clan-persistence.md)).
Every save of this screen records the season's guest clans in `guild_guest_clans` (see
[DATABASE_ARCHITECTURE.md](DATABASE_ARCHITECTURE.md)). A persisted guest clan is then treated like a member clan for two
things only: its members get the guild's **member role** (never the CoC Leader/Co-Leader roles,
which gate CWL admin rights), and it counts as tracked, so the poll cycle keeps its roster current.
For all CWL logic (family columns, `is_guest` badges, auto-assign guards) it stays a guest. A newly
added guest clan gets an immediate CoC fetch unless its member list is younger than 24h
(`ensure_cwl_clan_membership_tracked()` / `_cwl_clan_member_list_is_fresh()`). Admins remove old
guest clans under /clan management → Families → "Remove Guest Clan", which is refused while the
clan is on any non-cancelled season that is upcoming or still running (`is_cwl_event_active_or_upcoming()`:
latest `cwl_start_at` + 9 days). Removing a guest clan from a *season* (the Activity's Remove button)
leaves the persisted status alone.

Note for "why did nobody get a DM": the enrollment DM can only reach a player whose CoC account is
linked to a Discord user. A guest clan whose players never registered with ClashControl shows up in the
pool as "Not Linked" and "Notify New Pool Members" contacts nobody. Member-role rights for guest
clans are what give those players a reason to join the server and link.

**Coordinators** are managed per clan via a Discord select (`CWL_COORDINATOR_LIMIT`-capped),
independent of season status.

A **locked clan's row renders read-only** and any submitted change to it is silently reverted
server-side (`handle_post_clan_config`, `web_bridge.py`) — the game, not the admin, owns that
roster now (§10).

---

## 6. Enrollment phase

**Start Enrollment** is one confirmed action (`start_cwl_enrollment()`,
`QBdiscocmdshelper_cwl.py`) that does three things at once: seeds `cwl_signups` from the
**current live membership** of every guild-family clan (not last season's CWL attackers — a clan
new to CWL would otherwise seed zero signups despite having real members), runs an initial
auto-assignment seed (see §7), and sends the confirm/opt-out DM blast — because from the admin's
perspective this is one decision, not three.

**Signup DM**: a `discord.ui.DynamicItem`-based button pair (`CwlSignupResponseButton`,
`ui_cwl_roster.py`) — the first `add_dynamic_items()` registration in the codebase, chosen
specifically because a static `add_view()` view can't carry per-invocation data (which
player/event) without an extra lookup table, and this button must survive a bot restart
mid-signup-window without going dead. The callback re-reads live state on every click rather than
trusting closure state.

**Global cross-guild dedup**: a player pooled by two guilds (a shared clan, or an account-wide
expansion) gets exactly **one** enrollment DM for the whole season, tracked in
`cwl_player_season_status` — never one per guild. Their response fans out to every guild's local
mirror the instant it changes.

**Notify New Pool Members** re-runs the same pool resolution and DM-send machinery for anyone who
joined the pool *after* Start Enrollment already ran, sending to exactly
`resolve_cwl_pool_tags_missing_dm_sync()`'s set — the same function the season overview's "New
players without DM invitation" line counts, so the number shown and the number a click actually
reaches can never drift apart (tracker #0079's fix, 2026-08-30: they briefly could, when an
earlier settled-status exclusion was added to only one of the two).

**Remind Pending** (tracker #0038) DMs everyone still genuinely pending — its own resolver,
`resolve_cwl_pending_reminder_targets_sync()`, since unlike the "missing DM" set above it must
find people who *were* already DMed and haven't answered — grouped one message per Discord user
(not per account): a verbose personal intro plus a combined confirm/decline button set, after
retracting their stale original DM. The season overview's own "Ausstehend" line
(`split_cwl_pending_signups_by_link_sync()`) counts this same population — a pending, linked
signup counts only once its DM has actually gone out, matching exactly which players the board
renders with a ❓ icon (tracker #0078's fix, 2026-08-30).

**Player self-service** is entirely `/cwl preferences` (the Player CWL Hub Activity screen,
[plans/implemented/cwl-personal-hub.md](../../plans/implemented/cwl-personal-hub.md)) plus the DM buttons — there is no standalone `/cwl
signup`/`/cwl withdraw` slash command; an earlier design specified them but the player-facing
surface was redesigned around the Hub before they were built. `/cwl preferences` also works in
the bot DM (tracker #0128): the bot resolves the server from the caller's linked accounts (DM
server picker if several match), records it in `CACHE.pending_cwl_dm_guild`, and the Activity,
which has no `discordSdk.guildId` there, fetches it via `GET /api/cwl/dm-guild`
([plans/implemented/tracker-0128-cwl-preferences-in-dm.md](../../plans/implemented/tracker-0128-cwl-preferences-in-dm.md)).

The Hub's "this season" block is **not** bound to the server it was opened on (tracker
#0125/#0137): `_resolve_player_prefs_season_sync()` (`web_bridge.py`) takes the newest season among
that server's current event and every non-cancelled `cwl_signups` invitation of the user's accounts
on any server (`find_cwl_invitations_for_players_sync()`). Each row lists its inviting server(s),
the opening server first; the status buttons act on the first one's event (the answer then
propagates to the others as usual). An account nobody invited shows "Not invited yet". Block I also
shows each account's current clan.

### 6.1 Extended sign-up — the "Ersatzbank"/Bench status (tracker #0114)

`guild_config.cwl_signup_mode` is `'standard'` (confirm / opt out, the default for every guild) or
`'extended'`, toggled on the CWL Settings screen. Extended adds a third answer, **Ersatzbank /
Bench**: on the roster for the season rewards or as a backup, without attacking regularly. It is a
real answer (`passive`), with a standing-preference twin (`auto_passive`, seeded from
`user_players.cwl_permanent_bench`, offered as "Immer Ersatzbank" in the Player Hub) exactly as
`auto_confirmed` twins `confirmed`. That preference suppresses the season invitation DM the same
way a permanent opt-out does — it already answers for the player — and the same
`cwl_optout_send_dm_anyway` checkbox brings the DM back for either of them.

**Who may be offered it is player-based, not guild-based** — `cwl_bench_enabled_for(discord_id,
guild_id)`: true when that guild is extended, or when the Discord user is a member of ANY extended
guild. A player receives exactly one sign-up DM per season, sent by whichever guild's event gets
there first, so a guild-only rule would hand out the option by luck of the sender. The same helper
gates the Player Hub's Bench button, the board's per-card context-menu entry, and every
server-side write (admin override, Hub status, preference mode).

**The status is never rewritten per guild.** A Bench player shows the bench icon on every board,
including a standard-sign-up guild's — that is the project owner's rule ("show the player's real
status"). What a standard guild does hide is the *chrome*: legend rows, the Hub's count lines and
the clan-column active/bench split appear there only when such a player is actually present, and
always on an extended guild. With no extended guild anywhere, no Bench status can exist and every
screen is exactly as before.

Bench counts as **answered** (`CWL_SETTLED_STATUSES`), so those players are never re-invited or
reminded. Auto-assignment is unchanged and status-agnostic. The clan column header splits its fill
count (`12 + 3<bench icon> / 15`) so an admin sees how many real attackers a roster has, and the roster
announcement marks a bench player's line.

**One icon everywhere** (tracker #0117): the Activity renders `cwl_bench.svg`; Discord can't render
an SVG, so the bot ships the same artwork as the **application emoji** `cwl_bench`
(`BotEmojis.CWL_BENCH`, generated to `clashcontrol/icons/emoji/cwl_bench.webp`) — part of the general
application-emoji mechanism every custom icon now uses (see [plans/implemented/app-emoji-migration.md](../../plans/implemented/app-emoji-migration.md)
and the Quick reference in [AGENTS.md](../../AGENTS.md)). Text uses `bench_emoji()` through a
`{bench}` placeholder in the translation strings; buttons pass `bench_button_emoji()` to
`Button(emoji=...)`, since a custom emoji cannot live in label text. Until the emoji resolves,
everything falls back to 🪑.

**Switching a guild to extended mid-enrollment upgrades the DMs it already sent**
(`upgrade_pending_cwl_dms_for_bench()`): every still-unanswered DM whose recipient is now
bench-enabled — including DMs another guild sent to one of this guild's members — is edited in
place, the Bench explanation appended to its existing text (a roster-update DM keeps its "where and
when you play" part) and its buttons rebuilt from the accounts of that message that are still
pending. Idempotent, paced, and tolerant of a deleted or blocked DM. Switching back never touches
sent DMs: a leftover Bench button records a real, displayable status.

---

**DM guard**: `CONFIG.cwl_dm_restrict_to_admin` (`_dm_guard_blocks()`) — hardcoded `False` on
PROD, defaults `True` on DEV with a PROD-tester allowlist. Every CWL bulk-DM sender in the
codebase calls this.

---

## 7. Manage Teams board

A Discord Activity (`activity/client/src/enrollmentBoard.ts`) — participating clans as columns, an
Unassigned pool, and an "Assigned to other Guild" pseudo-column for a placement that belongs to
another guild's event. This entirely replaced an original design for a native-Discord
skill/reliability-scored suggestion engine plus a separate override screen; the project owner
chose a human-driven drag-and-drop board instead. `skill_score` (league-weighted average
stars/attack, trailing 3 CWL months) exists purely as a **display/sort** field — it has never fed
an assignment decision.

**Initial auto-assignment**: each candidate player's own single most recent *real* CWL attack
(`attack_order > 0`, any clan they've ever played for) determines their suggested clan, if that
clan is participating this season. The candidate pool is **every current member of every guild
family clan** (not just participating ones) plus, if the guild's `cwl_enrollment_include_all_
linked_accounts` toggle is on, every other CoC account linked to the same Discord user. Every
placement — automatic or drag-and-drop — routes through one function,
`assign_cwl_player_sync()`, specifically so a race between an automatic guess and a real human
placement can't silently double-book a player: a `deliberate=False` (automatic) call never
overrides an existing claim, deliberate or not.

**Cross-guild conflict guards**: before writing a placement, `assign_cwl_player_sync()` purges the
player from every *other* shared clan they're currently placed in, and refuses a deliberate
placement that would double-book them into a **different** guild's private (non-shared) roster
for the same season — that conflict has to be resolved in the other guild's own board.

**Right-click menu** on a card offers admin-settable enrollment status
(Confirmed/Declined/Pending) — the last-action-wins rule runs both directions: an admin's later
override beats an earlier player DM response, and vice versa, since both paths write through the
same global `cwl_player_season_status` update function.

**Live polling** (`GET /api/cwl/enrollment/wait`, a long-poll bumped by any write) keeps the board
current across every open session without a fixed interval poll.

**Card coloring**: green when a player's live `current_clan_tag` already equals their
`assigned_clan_tag`, amber when it doesn't, no color when their current clan is unknown or
they're unassigned — this exact computation is reused verbatim by the roster-announcement DM
(§8) and the switch-monitoring sweep (§10), so the board, the DM and the alarms can never
disagree about the same fact.

---

## 8. Preparation phase — Start Preparation

**"Start Preparation"** (`announce_cwl_rosters()`, `QBdiscocmdshelper_cwl.py` — see §4 on why the
label and the function name differ) DMs every assigned
player where they play and when, tailored to the board's own green/amber split:

- **Green**: "you're already in **X**, CWL starts `<t:…:F>` (`<t:…:R>`)."
- **Amber**: "you're in **Y**, move to **X** *well before* `<t:…:F>` — here's the link
  (`coc_clan_profile_url()`)." An unknown current clan renders amber, deliberately — amber's text
  stays true regardless of where they actually are; green would assert something unverifiable.

Grouped **one DM per Discord user**, never per account, so a main and an alt in two different
clans starting at different times arrive as one coherent message. A shared clan is announced only
by its **owner** guild, to avoid two guilds double-announcing the same player.

Refuses outright — no partial send — if any participating clan still has no `cwl_start_at`,
or one outside the season's start window (`out_of_season_start_times`), naming the offending clans. The confirm dialog separately warns (not blocks) if any clan's roster
is short of its configured size, and asks whether to proceed anyway.

Marks each successful send `notified` + `notified_clan_tag`, which is what makes the action
idempotent and the button self-managing: it disappears once everyone announced is up to date, and
reappears the moment a late arrival is assigned. This is also the first and only writer of the
`signup_open → announced` transition.

---

## 9. Batched roster-update DMs

Changing the board *after* players were told where they play does not risk a DM per drag.
"Pending" is **derived**, never queued: a player is pending iff `assigned_clan_tag !=
notified_clan_tag` (moved), `notified_clan_tag IS NULL` (never told — a late add), or a
`cwl_dropped_notified_players` tombstone exists (removed entirely). A player dragged A→B→A
therefore self-cancels and owes nobody a DM — the avalanche protection is structural, not a
debounce timer.

`resolve_cwl_pending_roster_updates_sync()` computes the three buckets; `send_cwl_roster_updates()`
sends them, grouped per Discord user like every other CWL batch. A player whose clan was removed
entirely from the season, or who was **never** contacted at all this season (their clan joined
late), gets special handling: the latter receives **one** combined DM carrying both the roster
information *and* the confirm/opt-out buttons — never a separate enrollment DM followed by a
separate assignment DM.

**Three triggers, one implementation:**
1. A "Send Roster Updates" button on the board's own footer, beside Close.
2. A DM to whoever closes the board with updates still outstanding — the spec asked for an
   ephemeral here, which is impossible (no live interaction token survives `discordSdk.close()`);
   delivered as a DM instead, through the `POST /api/cwl/activity-closed` hook that already fires
   on every close.
3. The CWL Management Hub's own button, relabeled "Send Roster Updates" and highlighted
   (`ButtonStyle.danger`) whenever anything is pending — the same slot "Start Preparation" occupied
   before Preparation began.

Removing a participating clan mid-Preparation tombstones its already-announced players (routed
into the same batch); adding one runs the auto-assignment seed against it, producing "moved" or
"new" entries depending on whether those players were already announced elsewhere this season.

---

## 10. War phase

**Detection costs zero extra CoC API calls.** A once-per-cycle sweep,
`check_cwl_roster_switches()` (hooked in next to `sweep_cwl_ended_flags()`, the established
pattern for cheap fleet-wide CWL housekeeping), watches for a clan's CWL roster locking:

- **Primary signal**: an `is_cwl=1` `war_summary` row for the clan's current season — read off
  the mandatory current-war fetch every actively-polled clan already gets.
- **Fallback**: a `cwl_league_groups` row now existing for `(season, clan_tag)` — covers
  private-warlog clans the primary signal can't observe directly, populated opportunistically by
  the existing CWL fallback path.

The **first** trigger to fire for a clan stamps `cwl_event_clans.locked_at` — write-once, the
single source of truth every consumer reads. An earlier design proposed force-promoting every
participating clan into the every-cycle fetch bucket while monitoring; that was **not built** —
it would recreate exactly the load pattern two prior fixes (tracker #0009's RSS plateau, #0017's
redundant mid-month fetches) removed, and buys nothing over the existing ~30-minute membership
staleness across a multi-*day* window.

**On lock**, two things happen immediately:
1. `snapshot_cwl_locked_clan_roster()` records who was actually in the clan — via
   `CACHE.get_league_group()` (authoritative), falling back to live membership — into
   `cwl_locked_clan_members` (write-once, see §1).
2. `reconcile_cwl_locked_clan_roster()` drops every assigned-but-ineligible player back to the
   unassigned pool and DMs them once, automatically, that they missed the roster — they already
   received the move instruction and two escalating alarms, so silence would leave them expecting
   to play.

The guild's own `cwl_events.status` flips to `war` the moment its *first* clan locks.

**Roster freeze**, enforced in `assign_cwl_player_sync()` — the single write path every placement
goes through — refuses any move into or out of a locked clan, **except** placing a player who was
actually in it at lock time (`cwl_locked_clan_members`). The board mirrors this: a locked column
shows a 🔒 badge, its cards are non-draggable, and it refuses drops except from an eligible
player. Season deletion is blocked entirely once any participating clan has locked.

**Switch-verification alarms**: for anyone assigned-but-not-yet-switched in a still-open clan, an
escalating DM fires at **T-24h** then **T-2h** before their clan's `cwl_start_at`
(`_due_cwl_alarm_stage()` always jumps to the most urgent still-due stage, so a bot outage across a
threshold never sends a now-pointless early nudge). A stage already sent is never re-sent, even
across many sweep cycles inside one window.

**Leadership**: a live-queried "Still Missing" section in the CWL Management embed (both entry
points, same shared content layer) lists who hasn't switched per clan, or "roster locked" once it
has. Separately, **30 minutes before** a clan's start, its coordinators get one consolidated
status DM — roster fill (X/roster_size) and who specifically hasn't transferred yet — deliberately
just the one message rather than an earlier design's *second* T-2h escalation, which said nearly
the same thing 90 minutes apart; players still get both of their own alarms, so no lead time is
lost.

---

## 11. Cross-cutting

**i18n**: `clashcontrol/translations/{en,de}.json`, top-level `cwl.*` namespace — `settings`,
`management`, `player_hub`, `activity`, `setup`, `template`, `phase`, `start`, `update`, `alarm`,
`reminder`. Every user-facing string in this feature goes through `t()`.

**Retention** (shipped 2026-08-30). `guild_config.cwl_retention_months` is enforced by
`WarHistoryDB.purge_expired_cwl_events()`, run as Step 0.6 of `ClashControl.py`'s nightly maintenance —
before the VACUUM/REINDEX pass, so the freed pages are reclaimed in the same run. `0` means "keep
indefinitely" and purges nothing. **New servers start at 12 months** (`CWL_RETENTION_MONTHS_NEW_GUILD`,
since 2026-09-23); servers that existed before keep whatever they had, 0 included. The upsert in
`save_guild_config()` enforces that structurally: it writes the default only into a brand-new row, and
overwrites an existing row's value only when the saved config actually carries the key — so no code
path that happens to save a partial config can ever move a "keep indefinitely" server onto 12 months
and start purging its seasons. The column's DDL default stays 0 so fresh and existing databases agree.

Scoped **by season age, not by event status**: there is deliberately no `completed` status in this
lifecycle (`draft → signup_open → announced → war`, plus `cancelled`) — a finished season simply
stays in `war` forever, so status cannot identify what is over. The `cwl_season` key can, since
`YYYY-MM` is zero-padded and therefore sorts chronologically as a plain string; once a season's own
calendar month is far enough in the past it is finished whatever status its row sits in, and an
abandoned year-old `draft` is exactly as purgeable as a completed season. Future seasons are never
at risk, their month not being in the past at all.

`cwl_events` deletion cascades to `cwl_event_clans` / `cwl_signups` / `cwl_assignments` /
`cwl_shared_clan_guilds` / `cwl_dropped_notified_players`. The **cross-guild** tables
(`cwl_locked_clan_members`, `cwl_player_season_status`, and since 2026-09-23 `cwl_shared_clans` —
cascading to `cwl_shared_clan_players` — which was missed until then and left orphans behind) are
keyed by `cwl_season` with no FK to `cwl_events`, and hold data shared between guilds — purging them on one guild's retention would
destroy state another guild still keeps. They are therefore swept **referentially** instead: a
season's rows go only once no `cwl_events` row anywhere still references that season. A guild set
to "keep indefinitely" keeps its event, which keeps the shared rows alive for everyone.

**Sign-up DM references** (2026-09-23). `cwl_player_season_status.dm_sent_via_message_id` /
`dm_sent_via_channel_id` point at each player's sign-up DM so it can be re-rendered, upgraded with
the bench button or retracted. Players who delete the DM instead of answering leave references to
messages that no longer exist, and the rows themselves live until retention (default: forever). Two
mechanisms clear them, both touching only those two columns — `dm_sent`, `dm_sent_at` and the answer
stay, so nobody is ever invited twice because of this:
- **self-healing**: a fetch that returns 404 clears that reference at once
  (`clear_cwl_dm_message_ref_sync()`, called by the bench upgrade and the Player Hub's DM reconcile);
- **nightly** (Step 0.7, right after the retention purge): `purge_stale_cwl_dm_refs_sync()` drops
  references older than `CWL_DM_REF_MAX_AGE_DAYS` (30) **and** from a season whose month has
  passed, so a running season is never touched however early its enrollment opened.

`/admin cleanup_messages` does not cover these: it only walks server channels CACHE tracks
messages in, never DM channels or this table.

**Docs**: this file, which is the single design record alongside the two companion plans listed at
the top. It lived at the repo root until 2026-08-30 and moved to `clashcontrol/docs/` once the feature
was complete — it is reference documentation for a shipped system, not a build record, so it
belongs with the other deep-dive docs rather than in `plans/implemented/`. It carried a `_PLAN` suffix until 2026-12-13, when its implemented sibling plans moved to
`plans/implemented/` and it was renamed to match what it is.

---

## 12. DM interaction foundation (Phase 0)

Generic bot infrastructure this feature needed and built first, not CWL-specific: a guild-context
resolver for DM-invoked commands (`resolve_guild_context()`, `QBdiscocmdshelper.py`), a DM
guild-picker for a caller linked into more than one guild, and an `on_message` DM handler —
fulfilling a long-standing backlog item. Shipped and stable; documented in
[clashcontrol/docs/CODE_STRUCTURE.md](CODE_STRUCTURE.md), not repeated here.

---

## Verification

`.\run_tests.ps1` after any change — CWL-specific suites: `tests/unit/test_db_manager_cwl_roster.py`,
`tests/discord/test_ui_cwl_roster.py`, `tests/discord/test_web_bridge.py`,
`tests/integration/test_cwl_start_enrollment.py`, `tests/integration/test_cwl_start_and_switch.py`,
`tests/integration/test_cwl_war_phase.py`, `tests/unit/test_cwl_clan_ownership.py`,
`tests/unit/test_db_manager_cwl_shared_clans.py`, plus the Player Hub's own suite (see its plan).
`activity/client` and `activity/server` each have `npm run build` / `tsc --noEmit` as their
verification (no frontend test framework).

**Live-verified** (2026-08-30): the phase-model/war-phase/batched-DM work
([plans/implemented/cwl-phase-model-and-war-phase.md](../../plans/implemented/cwl-phase-model-and-war-phase.md)) plus the coordinator role/notification work
([plans/implemented/tracker-0085-0086-0087-cwl-coordinator-role.md](../../plans/implemented/tracker-0085-0086-0087-cwl-coordinator-role.md)) are deployed to PROD and
confirmed working by the project owner. The one exception, by explicit decision rather than
oversight: the CWL coordinator @mention in the channel war notification (tracker #0087) can only
fire during a real CWL war day, so it goes live unverified — if it doesn't work it surfaces as an
ordinary bug report, and the failure mode is a missing reminder, not broken state.
