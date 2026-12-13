# Discord Activity and Bridge API — Architecture (as built)

The bot's web UI runs as a **Discord Activity**: a web app that Discord renders in an iframe inside
the client. It exists because Discord's own components cannot do tables (modals cap at 5 items,
messages have no grid, select menus eat whole rows). It hosts the CWL clan-config table, the
CWL enrollment ("Manage Teams") board, the player CWL preferences / sign-up status screens, and a
landing page.

- Deploy, hostnames, tunnels and the PROD runbook: [activity/README.md](../../activity/README.md).
- How it was built, phase by phase (history, with the reasoning at the time):
  [CWL_CLAN_CONFIG_ACTIVITY_PLAN.md](../../plans/implemented/CWL_CLAN_CONFIG_ACTIVITY_PLAN.md).
- The CWL workflow the screens belong to: [CWL_ROSTER_PLANNING.md](CWL_ROSTER_PLANNING.md).

## Components

```
Discord client ──iframe + @discord/embedded-app-sdk──▶ Cloudflare Pages   (activity/client)
                                                         │ fetch('/api/...') via Discord's proxy
                                                         ▼
                                                      Cloudflare Worker  (activity/server, Hono)
                                                         │ HTTPS + X-Bridge-Secret
                                                         ▼
                                                      cloudflared tunnel (next to the bot)
                                                         │
                                                         ▼
                              ClashControl bridge API (clashcontrol/web_bridge.py, aiohttp)
```

| Piece | Where | What it does |
|---|---|---|
| Client | `activity/client/src/` (plain TypeScript, no framework) | `main.ts` routes to `clanConfigTable.ts`, `enrollmentBoard.ts`, `playerPrefs.ts`, `signupStatus.ts`, `landingPage.ts`; texts via `i18n.ts` from the bot's translations |
| Worker | `activity/server/src/index.ts` | `POST /api/token`: OAuth2 code → token exchange (holds the client secret). Every other `/api/*` route verifies the Discord user, then proxies to the bridge with the shared secret |
| Bridge | `clashcontrol/web_bridge.py`, started by `start_web_bridge()` from the bot's setup hook | Runs **in the bot's own event loop** on `127.0.0.1:WEB_BRIDGE_PORT`, reading `CACHE`/`db_manager` directly: no second data store. Does not start unless `WEB_BRIDGE_PORT` and `WEB_BRIDGE_SECRET` are both set |

Two deployables (Pages and Worker) plus the tunnel; deploying one does not deploy the other (see
[activity/README.md](../../activity/README.md)).

## Bridge endpoints (route table at the end of `web_bridge.py`)

| Group | Routes | Used by |
|---|---|---|
| Health / texts | `GET /api/health`, `GET /api/i18n` | Worker, client |
| Clan config | `GET/POST /api/cwl/clan-config` | clan-config table |
| Screens | `GET /api/cwl/screen`, `GET /api/cwl/dm-guild`, `POST /api/cwl/activity-closed` | launch routing, landing page |
| Player | `GET/POST /api/cwl/player-prefs`, `POST /api/cwl/player-prefs/status` | player preferences, sign-up status |
| Enrollment board | `/api/cwl/enrollment` (+ `/wait` long-poll, `/assign`, `/status`, `/guest`, `/guest-clan/remove`, `/guest-players`, `/guest-players/remove`, `/send-updates`, `/notify-new-members`, `/remind-pending`), `/api/cwl/clan-names`, `/api/cwl/player-stats`, `/api/cwl/guest-search`, `/api/cwl/shared-clan/evict` | Manage Teams board |
| Tracker | `/api/tracker/items/...` | the tracker MCP server, not the Activity; see [BUG_FEATURE_TRACKER.md](BUG_FEATURE_TRACKER.md) |

## Auth and permissions (defense in depth)

1. The Activity launches in a guild (or DM) context; the SDK supplies the guild id.
2. The client runs Discord OAuth2 `authorize` (scopes `identify guilds`); the Worker exchanges the
   code. The client secret never reaches the browser.
3. The Worker identifies the user and attaches `{discord_user_id, guild_id}` plus the shared
   `X-Bridge-Secret` to every bridge call.
4. **The bridge never trusts the Worker's claim alone:** it checks the secret
   (`_check_secret`) and re-verifies permissions with the same logic as the bot's commands
   (guild administrator or configured admin, mirroring `check_admin_permissions()`).
5. The secret is a Wrangler secret on the Worker side and `WEB_BRIDGE_SECRET` in the bot's
   `.env`; never in the repo. Holding it also grants tracker-admin access (accepted for a
   single-admin setup).

## Launching

- Enabling Activities creates Discord's `PRIMARY_ENTRY_POINT` command; buttons in the bot's CWL
  messages launch specific screens.
- A launch the bot did not start (App Directory "Launch" button) shows the landing page
  (tracker #0135). Launch hints are claimed per Activity instance, so a stale screen choice cannot
  leak into a later launch (tracker #0136).

## Why Cloudflare (decided 2026-08-09)

Free tier without a credit card, no cold starts (Workers are always warm), and Discord's own
Activity proxy already runs on Cloudflare. The tunnel avoids port forwarding at the NAS.
