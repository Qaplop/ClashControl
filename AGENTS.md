# ClashControl — Project Playbook (AGENTS.md)

The rules for working on this repo, for every tool and collaborator (Claude Code loads it through
`CLAUDE.md`, Copilot through `.github/copilot-instructions.md`). How the system works is in the docs
([index](clashcontrol/docs/README.md)); incident write-ups are in the
[pitfalls cookbook](clashcontrol/docs/COPILOT_PITFALLS_COOKBOOK.md).

- **This repo is the only project memory.** Rules and lessons that should outlive a session go into
  this file or `clashcontrol/docs/` (open plans: `plans/`), never into a tool's private memory
  (Claude Code's `~/.claude/.../memory`, Copilot memories), which no other tool or machine sees.
  Write the rule the moment you learn it.
- **Apply each rule's scope literally.** Don't narrow it by your reading of its rationale (a
  `BOT_BUILD` bump was once skipped for an MCP file "because it never runs on the bot host"; Rule
  17 says the whole package). If unsure whether a case is in scope, ask.
- **Rule and pitfall numbers are stable IDs** cited from code, tests and docs. Never renumber; a new
  rule or pitfall takes the next free number.
- **Keep this file short** (budget: 330 lines, checked). One rule, one reason, one link; narratives
  and how-tos go to a doc.

---

## Automated checks

Run before committing; CI runs all of them on every push and pull request.

| Command | Checks |
|---|---|
| `.\run_tests.ps1` | the whole test suite (see [Testing](#testing)) |
| `python tools/checks/repo_rules.py` | BOT_BUILD bump (17), infrastructure names (16), `row[N]` marker (14), translation keys (6), doc links (13), changelog format, comment hygiene ([Code quality](#code-quality)), this file's length |
| `python tools/checks/static_baseline.py` | pyright strict + ruff: no NEW findings beyond `tools/checks/static_baseline.json`. Fixed some? `--update` and commit the lower baseline. Never raise it to pass |

The rule checks also run as a pre-commit hook (once per clone: `git config core.hooksPath
.githooks`). Bypassing a hook or check (`--no-verify`) needs the owner's explicit OK. The Rule 16
patterns are not in the repo: they live in the gitignored `tools/checks/infra_denylist.local.txt`
and the `INFRA_DENYLIST` CI secret.

---

## Cardinal rules — data safety, security, PROD

### 1) Hot/history schema parity: never let `main` and `history` drift
- DO: Apply every schema change to `main.x` and `history.x` identically, in the same commit and order.
- DO: Name every column explicitly on both sides of anything that crosses the boundary: copies
  (`INSERT INTO history.x (...) SELECT (...) FROM main.x`) **and reads** (`UNION ALL` of both).
- DON'T: Use a bare `SELECT *` across `main`/`history`: identical `CREATE TABLE` text does not mean
  identical physical column order (`ALTER TABLE ADD COLUMN` order differs per DB). Verify with
  `PRAGMA table_info`. `check_hot_history_schema_parity_sync()` (CRITICAL at startup) catches added
  or removed columns, not a pure reorder.
- WHY: Every row ever migrated to history once had a dozen values in the wrong columns, silently,
  and ~20 read paths had the same bug.
📖 [DATABASE_ARCHITECTURE.md](clashcontrol/docs/DATABASE_ARCHITECTURE.md) § Hot/History DB Split.

### 2) Account protection: never bypass security
- DO: Check `get_verified_player_owner()` and `get_any_player_owner()` before linking or re-linking.
- DON'T: Remove verified accounts without explicit bot-admin confirmation.
- WHY: Prevents account hijacking. 📖 [CODE_STRUCTURE.md](clashcontrol/docs/CODE_STRUCTURE.md) § Account Protection Architecture.

### 5) Environment awareness: explicit confirmation before every PROD access
- PROD bot root `<PROD_BOT_ROOT>`, data `${PROD_DATA_DIR}/data`, SSD from Windows `<PROD_SSD_UNC>`
  (real values only in local notes, Rule 16).
- DO: Get the owner's explicit confirmation before **any** read, write, list or search under a PROD
  path. The gate is **per access**: it doesn't carry over to another action, a repeat, or a subset.
- It covers every path that resolves to the NAS, including a mapped drive letter (real letter: the
  gitignored `clashcontrol/docs/POSTGRESQL_NAS.md` § Verified facts) and scratch-looking folders
  (its `Temp` is PROD storage). Stage large copies on a local disk with enough free space, never
  on the NAS.
- A technically safe mechanism (Rule 18) is never, by itself, permission to use it.
- DON'T: Hardcode machine-specific absolute paths. 📖 [README.md](README.md) § Deployment Locations.

### 16) Never commit real infrastructure details — placeholders only
- DO: Use `<PROD_BOT_ROOT>`, `${PROD_DATA_DIR}`, `<PROD_SSD_UNC>`, `HOST-NAME`, "server-machine".
- DON'T: Put a real hostname, IP, UNC path, drive path, hardware/vendor/model name or credential in
  any tracked file or commit message. Add every new real name to the local denylist and the CI
  secret. A plan mostly about the NAS/hosting setup stays local and gitignored.
- OK: in-game and Discord identifiers (clan/player tags, guild/channel ids) are public data.
- WHY: The repo is or may become public. Also never leave `.env` or another credential file focused
  in a window with Claude Code chat open ([DEV_ENVIRONMENT.md](clashcontrol/docs/DEV_ENVIRONMENT.md)).

### 18) Never open the PROD SQLite database over the network share
- WAL's shared-memory index and locks **do not work over SMB**; `mode=ro` doesn't help. Read-only
  queries over SMB once corrupted `clashcontrol.db` and took PROD down until restored.
- DO instead: analyse the PROD copy synced to DEV (`c:\python\ClashControl\data\`: that is what
  "check the PROD DB" means), run `sqlite3` on the NAS itself, or open a plain file copy. Same for
  `clashcontrol_history.db` and every tool (DB browsers, IDE plugins).
- Only with PROD confirmed stopped, and after Rule 5's confirmation: `PRAGMA locking_mode=EXCLUSIVE`
  (fails cleanly if PROD holds the file) or `?mode=ro&immutable=1`, briefly; a whole-file
  `quick_check` under the lock blocks PROD's restart for minutes, so verify a copy instead.
📖 Cookbook Pitfalls 62, 63, 64.

### 19) A credential must never be renderable — mask it at the type
- DO: Mark each secret field of a dataclass `field(repr=False)` **and** give the class an explicit
  `__repr__` rendering `<set>`/`<empty>` (a constant: no length, prefix or suffix).
- DO: Keep the secret list on the class (`_SECRET_FIELDS`, `clashcontrol/config.py`), pinned by a
  test that derives from it (`tests/unit/test_config_secret_masking.py`).
- WHY: Secrets leak through traceback locals, f-strings and test output: an unrelated assertion once
  printed PROD's Discord token via a generated `__repr__`.

---

## Coding rules

### 3) Single source of truth: CACHE only
- DO: Use `CACHE.*` for all runtime data; no shadow dicts/lists. Preserve unknown keys when updating
  CACHE dicts (Pitfall 7). 📖 [CODE_STRUCTURE.md](clashcontrol/docs/CODE_STRUCTURE.md) § Cache Management.

### 4) Search before creating
- DO: Search for an existing implementation before adding a helper. DON'T: Create near-duplicates.

### 6) i18n: no hardcoded user-facing strings
- DO: `t('key', ...)` for every Discord-visible text: ephemeral/DM pass `user_id` and `guild_id`,
  public pass `guild_id`.
- DO: Add every new key to **every** file in `clashcontrol/translations/` in the same edit, as text
  next to a related key, never by `json.load` → `json.dump` (unreviewable diff).
- DO: A change to an English string's meaning is ported to German in the same pass; wording-only
  tweaks the owner asks for in one language stay there.
- DO: Discord permission names in user text are quoted, in the client's exact label for that
  language (Latin uses English), via `bot_permissions.perm_label(perm, guild_id=, user_id=,
  scope=)` (`"server"` for role permissions, default `"channel"`). Never hard-code a name.
📖 [DISCORD_PERMISSION_LABELS.md](clashcontrol/docs/DISCORD_PERMISSION_LABELS.md).

### 7) Discord interaction lifecycle and button safety
- DO: Modal submit: `defer()` then `followup.send()`. Multi-step flows edit ONE message in place.
- DO: A callback that writes to the DB acknowledges first (`defer()`), then writes, then edits
  (`edit_original_response()`): a sync write can queue behind war writes and miss the 3 s deadline
  (reference: `_ack_cwl_dm_click()`, `ui_cwl_roster.py`).
- DO: Guard every side-effecting callback against a double click: session-scoped views use
  `claim_action()`/`release_action()`/`lock_buttons()`/`unlock_buttons()` (`ui_common.py`; Cancel
  claims too), listed in `tests/discord/test_ui_double_click_guards.py`; persistent DynamicItems
  re-check persisted state.
- DON'T: Call `response.send_message()` after the response was consumed.
📖 Pitfalls 4, 41, 49, 51; [CODE_STRUCTURE.md](clashcontrol/docs/CODE_STRUCTURE.md) § Discord.py Patterns.

### 8) Select dropdown persistence
- DO: When rebuilding a select, set `default=True` on the selected option (Pitfall 1).

### 9) External API calls through cache_manager only
- DO: All Discord/CoC API calls go through the cache_manager wrappers / cache objects, never directly
  from business logic. 📖 [RATE_LIMITING_IMPLEMENTATION.md](clashcontrol/docs/RATE_LIMITING_IMPLEMENTATION.md).

### 10) discord.py modal pattern
- DO: `class MyModal(discord.ui.Modal, title="..."):` with fields as class attributes, each
  `discord.ui.Label(text=..., component=discord.ui.TextInput(...))`; translate in `__init__`:
  `super().__init__(title=t(...)[:45])`, then `self.field.text = t(...)`.
- DON'T: Create TextInputs in `__init__` or use `TextInput(label=...)`. Labels over 45 characters
  break the whole modal (Pitfall 66).

### 11) Database access through db_manager only
- DO: `CACHE.db_manager.*`. DON'T: Raw SQL or sqlite access in runtime modules.
📖 [DATABASE_ARCHITECTURE.md](clashcontrol/docs/DATABASE_ARCHITECTURE.md).

### 12) DB operations must be idempotent
- DO: `INSERT OR IGNORE`, `CREATE TABLE IF NOT EXISTS`; migrations must survive a re-run.
- DO: DDL on a new column (index, constraint) goes right after its `_add_column_if_missing()` call,
  never after the table's `CREATE TABLE IF NOT EXISTS` (a no-op on an existing DB, so the column
  doesn't exist yet and DB init aborts; the bot once could not start).
📖 [DATABASE_ARCHITECTURE.md](clashcontrol/docs/DATABASE_ARCHITECTURE.md) § Migration Principles.

### 13) Documentation links: relative Markdown links
- DO: Link docs and files with relative Markdown links; code identifiers stay in backticks.
  `plans/implemented/` and `clashcontrol/docs/history/` are frozen records, not checked.

### 14) DB rows: named column access
- DO: `row_factory = aiosqlite.Row` / `sqlite3.Row`, then `row["column"]`; alias aggregates
  (`COUNT(*) AS cnt`).
- DON'T: `row[N]`: after an `ALTER TABLE` it once read `created_at` as `coc_role_enabled`, and under
  an explicit SELECT list every index shifts when a column is added. The rare legitimate case
  (PRAGMA output, one-column SELECT, parameter tuple) carries `# positional-ok: <reason>`.

### 17) Bump `BOT_BUILD` on every shipped code change
- DO: Increment `BOT_BUILD` in `QBcore.py` by one for any change to a shipped `.py` file (repo-root
  modules or anything under `clashcontrol/`, scripts and MCP included), once per batch you hand
  over, and name the build in the changelog entry. No bump for docs/tests only.
- DON'T: Touch `BOT_VERSION` (the owner's release number), or renumber/reuse builds.
- WHY: Deployment is a file copy. The startup line `Version: X.Y.Z  build N  src <fingerprint>`
  identifies the running code; the same build with a different `src` means a missed bump: trust
  the fingerprint. Read that line before analysing any log.

---

## Docs, plans and tracker

### 15) Keep docs, plans and tracker items current
A stale doc is a bug: it misleads every tool that follows it.

**15a. Docs.** Update anything documented in the **same** change, never as a follow-up; a
significant feature gets a doc or section; leave no reference to something moved or renamed. Docs
describe the current system; dated decisions and superseded designs go to
`clashcontrol/docs/history/`. List a new doc in the [docs index](clashcontrol/docs/README.md). A
changed `/` command updates its `/help` entry (`help()`, `QBdiscordcmds.py`) and
[README.md](README.md)'s command list; a new kind of stored personal data updates the Privacy
Policy (`activity/client/public/privacy.html`, bump "Last updated", ship with `deploy:prod`).

**15b. Plans.** Every implementation plan is saved in `plans/` (`plans/tracker-NNNN-short-slug.md`
for a tracker item, else `plans/short-slug.md`), never only in a tool's private location. After a
plan-mode approval, the very next action is writing that file. When fully implemented (code, tests
green, committed), `git mv` it to `plans/implemented/` in the same turn.

**15c. Tracker items.** Never set an item `implemented` without at least one manual test case
(`tracker_add_testcases`). Order: set `implemented` (with the commit) first, then add the cases,
which moves the item to `testing`; the reverse leaves it at `implemented`. Adding appends; remove a case
only when a later change made it obsolete, with a reason. A PASS on PROD with the build under test
also signs off the same DEV case (mark it passed, cite the PROD evidence), unless the case only
makes sense on DEV. 📖 [BUG_FEATURE_TRACKER.md](clashcontrol/docs/BUG_FEATURE_TRACKER.md) § Runbook.

---

## Workflow

### Deploys, PROD and the owner
- **The owner deploys and restarts the Python bot** on DEV and PROD, never you; don't offer it:
  say a deploy is needed and stop.
- Committing finished, tested work needs no permission; **push only when asked**. Every other
  PROD-affecting action (Activity `deploy:prod`, migration, restart, secret) needs the owner's go
  for **that** action. Never report "fixed" while it isn't live.
- **Deploying the Activity** means both halves under `activity/`, the Pages client and the Worker,
  even when asked for "the frontend" (a stale Worker fails silently). DEV needs no confirmation,
  PROD always does; record wrangler's URL in the changelog. 📖 [activity/README.md](activity/README.md).
- **DEV's `data/` and logs are a copy of PROD**, not a live process; `Starting ClashControl in
  PROD|DEV mode...` says where a log line ran. Features are tested on PROD.
- **Re-check before stating state:** `git status` / `git log --oneline -1` before any claim about
  what is committed, the PROD log's `Version:` line before any claim about what is deployed. To cite
  a commit, commit first and copy the hash from the output.
- **One-off PROD data fixes with heavy reads:** a read-only `generate` step against the synced copy
  on DEV writes a file; an idempotent `apply` step (explicit columns, PK-keyed, dry run by default)
  runs on the DB machine. Such a script goes in the project root, without real infrastructure, and
  is deleted after use.

### Git and parallel sessions
- Several agent sessions share this tree: `git status` can show changes you didn't make. Flag them;
  don't revert or "fix" them.
- Stage exact paths, never `git add -A` / `git add .`; read the staged list before committing. Never
  hide git errors (`2>/dev/null`): one failing path aborts the whole `git add`, and the commit then
  silently holds only what was staged before.
- Never `git checkout`/`git switch` on the live tree to inspect a branch (it swaps files under the
  running IDE, bot and `data/`); use `git diff a b`, `git show ref:path` or `git worktree add`.

### Working style
- Prefer minimal diffs and existing patterns; prefer editing one message over many ephemerals.
- **Several tracker items in one request:** assess each first (what it can reuse, what the data
  can't support) and come back with options; a free-text scope answer beats a picked option label.
- **Remove a cost before relocating it:** before moving expensive work (sleep window, thread,
  schedule), ask why it exists and say which option eliminates and which relocates. Users interact
  during the sleep window: a relocated stall is still a stall.
- **Before touching a file**, check [backlog.txt](backlog.txt) for an item deferred to "the next
  time this code is touched"; if your change lands there, fold it in and remove the entry.
- **Something odd on DEV** (unexpected crash, mangled patch script, NAS PostgreSQL):
  [DEV_ENVIRONMENT.md](clashcontrol/docs/DEV_ENVIRONMENT.md).

### Testing
- **Run tests only through `.\run_tests.ps1`** (it encodes the deselects); filters as trailing args:
  `.\run_tests.ps1 -k my_test`. While iterating: `-Changed` (`-Changed -Since origin/main` after
  committing). Before every commit: the full run (about a minute; `-Serial` to debug ordering).
  Quote the full run's total in the changelog, never a `-Changed` count.
- Keep tests parallel-safe: never write into the source tree (use `tmp_path`), restore every global
  you change (CACHE, `TranslationManager`, module dicts). A test that fails only in the full run:
  reproduce it alone, fix the cause ([TEST_CONCEPT.md](clashcontrol/docs/TEST_CONCEPT.md) § 9).

### Code quality
- Type hints on every new function (specific types, `List[Dict[str, Any]]`, not `list`);
  docstrings with parameters, return value and raised exceptions.
- Comments state the current *why*, briefly; history (dates, incidents, old values) belongs in the
  changelog, a plan or `clashcontrol/docs/history/`. Fix a comment that became wrong in the same
  change. Enforced by `repo_rules.py comments`: no comment block over 20 lines, and a changed file
  may not gain dated (`YYYY-MM-DD`) comment lines.
- Wrap Discord calls in `try/except` (`NotFound`, `Forbidden`, `HTTPException`), use
  `discord_retry()` for rate limits, log with context (user id, clan tag), answer users via `t()`.

### Changelog
- Every shipped change gets an entry at the TOP of [changelog.txt](changelog.txt), unasked: marker
  `YYYY-MM-DD (N)` with today's date, **`N` restarting at (1) every day** (read literally; don't
  re-derive it from the file), and `Build N.`
- A few lines: what changed and why, the files, the full-suite total. Analyses go to the plan or
  tracker item. Older entries: [history/](clashcontrol/docs/history/changelog-2026-02-to-2026-09.txt).

---

## Before you add …

Core idioms: user text `t('key', user_id=..., guild_id=...)`; CoC clan
`await CACHE.coc_clan_cache.get_clan(tag)`; DB `await CACHE.db_manager.*`. Before adding any of
these, read its recipe in [RECIPES.md](clashcontrol/docs/RECIPES.md): a slash-command mention in
text, a paging select, a tutorial step, a `/setup` check, a loop over stored guild config or a new
per-guild table, an automation that posts or assigns roles, install permissions, a failure only a
guild admin can fix, a role change, a custom emoji, a new Town Hall level.

---

## Pitfalls you will hit

Numbers are the [cookbook](clashcontrol/docs/COPILOT_PITFALLS_COOKBOOK.md)'s (its index lists all).

- **7** Rebuilding a CACHE dict drops unknown keys → update in place.
- **10** A new column stays NULL up to 12 h → add it to `_ESSENTIAL_CLAN_FIELDS` (not `is_deleted`).
- **14** Phase-1 skip logic needs BOTH guards: `track_war_updates=False`, then `is_deleted=True`.
- **15** `bot.get_channel()` returning `None` ≠ deleted → confirm with `fetch_channel()`, purge only on `NotFound`.
- **16, 21, 57** GC: `to_thread` can't help an atomic C call; automatic gen-2 pauses look like slow API; thresholds change meaning across Python versions. Policy: [PERFORMANCE_TUNING.md](clashcontrol/docs/PERFORMANCE_TUNING.md).
- **20** Persistent views dispatch before CACHE/DB finished loading → gate on `fully_initialized`.
- **22** `ClashControl.py` top-level code runs twice → guard registrations by name.
- **26** A sync DB write inside an async interaction callback → `to_thread` it.
- **35** Two callers of one detect-then-persist function race → per-key `asyncio.Lock`.
- **37** `cwl_signups` is an enrollment-time snapshot → re-resolve owners live.
- **38** A persistent button is a foreign key into the DB → the row must outlive the message.
- **41, 49, 51** Re-entrancy: guard every side-effecting handler of a view, not just the reported one.
- **45** A blanket `AsyncMock` makes `response.is_done()` async → use the shared `mock_interaction`.
- **55** coc.py Timestamp reprs contain a live countdown → never compare or key on them.
- **56** `await` inside a loop over a data-sized collection → batch it.
- **62–64** WAL over SMB, `.recover`, exclusive mode (Cardinal Rule 18).
- **69** coc.py war objects are lazy and one-shot → `prime_war_lazy_properties()` before threads.
- **70** `CACHE.get_clan_name(tag)` defaults to "Unknown" → pass the fallback: `get_clan_name(tag, tag)`.
- **71** DM work: `guild_only()` is a no-op on subcommands; DEV commands are guild-only, test DMs on PROD.
- **72** Ephemeral edits need a token younger than 15 minutes.
- **74** Maintenance modes close the DB: nothing may reopen it; background tasks retry on `DatabaseMaintenanceError`.
- **75** Every DML on the async connection opens a transaction → always commit (or roll back).
- **76** `war_summary` numbers can be `WAR_SUMMARY_UNKNOWN` (-1) → aggregate with `CASE WHEN col >= 0`.
- **78** `followup.send(wait=True)` messages have no guild → set `message.guild` yourself.
- **79** FTS5 depends on the interpreter's SQLite → probe at startup, keep the index fail-soft.
- **81** Deleting a tracked message: `NotFound` is fine; any other error skips the follow-up step.
- **82, 83** Don't trust a stored `source` marker written by several paths; don't overload one column with two facts.
- **84** An index with wrong planner statistics wins once an IN list grows → `+col` in lookups; check plans at PROD sizes.
- **85** `cycle_idle_event` fires before the cycle's tail; a plain `BEGIN` can't wait out another writer → no DB jobs alongside cycles; `BEGIN IMMEDIATE`.
