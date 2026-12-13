# ClashControl documentation index

Rules and conventions for working on this repo are in [AGENTS.md](../../AGENTS.md). The docs below
describe how the system works **today**. Dated decisions, incidents and superseded designs live
in [history/](history/), implementation plans in [plans/](../../plans/) (open) and
[plans/implemented/](../../plans/implemented/) (done).

## Architecture

| Doc | What it covers |
|---|---|
| [CODE_STRUCTURE.md](CODE_STRUCTURE.md) | Module responsibilities, data flows, function trees |
| [CLAN_AND_WAR_CYCLE_ARCHITECTURE.md](CLAN_AND_WAR_CYCLE_ARCHITECTURE.md) | The update cycle: phases, clan/CWL schema, coc_client init |
| [DATABASE_ARCHITECTURE.md](DATABASE_ARCHITECTURE.md) | SQLite schema, hot/history split, nightly maintenance, backup, troubleshooting |
| [ACTIVITY_ARCHITECTURE.md](ACTIVITY_ARCHITECTURE.md) | Discord Activity, Cloudflare Worker, bridge API, auth model |
| [RATE_LIMITING_IMPLEMENTATION.md](RATE_LIMITING_IMPLEMENTATION.md) | CoC API rate limiting, parallel fetch pipeline |

## Features and domain rules

| Doc | What it covers |
|---|---|
| [CWL_ROSTER_PLANNING.md](CWL_ROSTER_PLANNING.md) | The whole CWL roster workflow: phases, schema, permissions, DMs |
| [CLAN_WAR_TRACKING.md](CLAN_WAR_TRACKING.md) | `track_war_updates` tiers, promotion/demotion, why `war_summary` coverage is asymmetric |
| [WAR_FILE_MANAGEMENT_RULES.md](WAR_FILE_MANAGEMENT_RULES.md) | War temp/archive file lifecycle |
| [REGISTRATION_MESSAGE_WORKFLOWS.md](REGISTRATION_MESSAGE_WORKFLOWS.md) | Player registration and notification workflows |
| [BUG_FEATURE_TRACKER.md](BUG_FEATURE_TRACKER.md) | Bug/feature tracker: item lifecycle, bridge API, MCP server, runbook |
| [COC_GAME_MECHANICS.md](COC_GAME_MECHANICS.md) | Clash of Clans facts the code relies on (CWL schedule, war states) |
| [DISCORD_PERMISSION_LABELS.md](DISCORD_PERMISSION_LABELS.md) | Discord permission names per language |

## Operations, performance, testing

| Doc | What it covers |
|---|---|
| [PERFORMANCE_TUNING.md](PERFORMANCE_TUNING.md) | Read before touching any update-cycle performance knob: GC policy, stall diagnostics, DB cache |
| [ARCHIVE_SCAN_PERFORMANCE_ANALYSIS.md](ARCHIVE_SCAN_PERFORMANCE_ANALYSIS.md) | Archive-directory rescan cost; deferred optimization and when to revisit it |
| [POSTGRESQL_LESSONS.md](POSTGRESQL_LESSONS.md) | Why the bot stays on SQLite (2026-12-12 benchmark) and lessons if that ever changes |
| [TEST_CONCEPT.md](TEST_CONCEPT.md) | Test tiers, fixtures, CI, coverage targets |
| [COPILOT_PITFALLS_COOKBOOK.md](COPILOT_PITFALLS_COOKBOOK.md) | Detailed write-ups behind the playbook's pitfalls (incidents, examples) |
| [RECIPES.md](RECIPES.md) | How to add common things (emoji, TH level, /setup check, guild loops, permissions) |
| [DEV_ENVIRONMENT.md](DEV_ENVIRONMENT.md) | DEV machine and tooling quirks (hardware fault, Git Bash, editor risk, NAS PostgreSQL) |
| [activity/README.md](../../activity/README.md) | Activity setup, deploy and PROD runbook |

## History

| Doc | What it covers |
|---|---|
| [history/DATABASE_ARCHITECTURE_HISTORY.md](history/DATABASE_ARCHITECTURE_HISTORY.md) | Migration phases, maintenance incidents, superseded DB designs |
| [history/PERFORMANCE_TUNING_HISTORY.md](history/PERFORMANCE_TUNING_HISTORY.md) | Withdrawn GC policy (build 12) and why |
| [history/CODE_COMMENT_HISTORY.md](history/CODE_COMMENT_HISTORY.md) | Original text of the long dated code comments condensed in Build 224 (measurements, incidents) |
| [history/changelog-2026-02-to-2026-09.txt](history/changelog-2026-02-to-2026-09.txt) | Changelog entries before 2026-10-01 |

Local-only (gitignored, real infrastructure details): `POSTGRESQL_NAS.md`.
