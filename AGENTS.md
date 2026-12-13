# ClashControl — Project Playbook (AGENTS.md)

The rules for working on this repo, for every tool and collaborator (Claude Code loads it through
`CLAUDE.md`, Copilot through `.github/copilot-instructions.md`). How the system works is in the docs
([index](clashcontrol/docs/README.md)); detailed incident write-ups are in the
[pitfalls cookbook](clashcontrol/docs/COPILOT_PITFALLS_COOKBOOK.md).

- **This repo is the only project memory.** Rules, conventions and lessons that should outlive a
  session go into this file or `clashcontrol/docs/` (open plans: `plans/`), never into a tool's
  private memory (Claude Code's `~/.claude/.../memory`, Copilot memories): those are invisible to
  every other tool and machine (project owner, 2026-12-13). Write the rule the moment you learn it.
- **Apply each rule's scope literally.** Don't narrow it by your own reading of its rationale; if
  unsure whether a case is in scope, ask (2026-09-06: a `BOT_BUILD` bump was skipped for an MCP
  file "because it never runs on the bot host"; Rule 17 says the whole package).
- **Rule and pitfall numbers are stable IDs** cited from code, tests and docs. Never renumber; a new
  rule or pitfall takes the next free number.
- **Keep this file short.** One rule, one reason, one link. Incident narratives and long examples
  go to the cookbook or a doc, and this file links to them.

---

## Automated checks

Run before committing; CI runs all of them on every push and pull request.

| Command | Checks |
|---|---|
| `.\run_tests.ps1` | the whole test suite (see [Testing](#testing)) |
| `python tools/checks/repo_rules.py` | BOT_BUILD bump (Rule 17), real infrastructure names (Rule 16), `row[N]` without marker (Rule 14), translation key parity (Rule 6), changelog format, relative links in docs (Rule 13) |
| `python tools/checks/static_baseline.py` | pyright strict + ruff: no NEW findings beyond `tools/checks/static_baseline.json`. Fixed some? Run it with `--update` and commit the lower baseline. Never raise the baseline to make a check pass |

The fast rule checks also run as a pre-commit hook: enable it once per clone with
`git config core.hooksPath .githooks`. Bypassing a hook or check (`--no-verify`) needs the project
owner's explicit OK. The Rule 16 patterns are deliberately not in the repo: they live in the
gitignored `tools/checks/infra_denylist.local.txt` and the `INFRA_DENYLIST` CI secret.

---

## Cardinal rules — data safety, security, PROD

### 1) Hot/history schema parity: never let `main` and `history` drift
- DO: Apply every schema change to `main.x` and `history.x` identically, in the same commit and order.
- DO: Name every column explicitly on both sides of anything that crosses the boundary: copies
  (`INSERT INTO history.x (...) SELECT (...) FROM main.x`) **and reads** (`UNION ALL` of both).
- DON'T: Ever use a bare `SELECT *` across `main`/`history`. Identical `CREATE TABLE` text does not
  mean identical physical column order: `ALTER TABLE ADD COLUMN` sequences differ per DB, and
  `CREATE TABLE IF NOT EXISTS` never reorders an existing table. Verify with `PRAGMA table_info`.
- DO: Trust `check_hot_history_schema_parity_sync()` (CRITICAL log at startup) for added/removed
  columns; a pure reorder is not flagged, which is why the explicit-columns rule exists.
- WHY: 2026-08-14, every row ever migrated to history had landed a dozen values in the wrong columns
  (`stars`, `date`, `war_tag`), silently; 2026-08-16, ~20 read paths had the same bug.
📖 [DATABASE_ARCHITECTURE.md](clashcontrol/docs/DATABASE_ARCHITECTURE.md) § Hot/History DB Split.

### 2) Account protection: never bypass security
- DO: Check `get_verified_player_owner()` and `get_any_player_owner()` before linking or re-linking.
- DON'T: Remove verified accounts without explicit bot-admin confirmation.
- WHY: Prevents account hijacking. 📖 [CODE_STRUCTURE.md](clashcontrol/docs/CODE_STRUCTURE.md) § Account Protection Architecture.

### 5) Environment awareness: explicit confirmation before every PROD access
- PROD bot root `<PROD_BOT_ROOT>`, PROD data `${PROD_DATA_DIR}/data`, PROD SSD from Windows
  `<PROD_SSD_UNC>` (set via the environment; real values only in local notes, Rule 16).
- DO: Get the owner's explicit confirmation before **any** read, write, list or search under a
  PROD path. The gate is **per access**: a confirmation for one action does not carry over to
  another, a repeat, or a subset of it, even minutes later.
- The gate covers every path that resolves to the NAS, including a Windows drive letter mapped to
  it and folders that look like scratch space (its `Temp` folder is still PROD storage). The real
  drive letter is in the gitignored `clashcontrol/docs/POSTGRESQL_NAS.md` § Verified facts. Stage
  large copies on a local disk (check free space first), never on the NAS (2026-08-14: ~9 GB were
  written to a NAS temp folder during a recovery without asking).
- A technically safe mechanism (Rule 18) is never, by itself, permission to use it.
- DON'T: Hardcode machine-specific absolute paths.
📖 [README.md](README.md) § Deployment Locations.

### 16) Never commit real infrastructure details — placeholders only
- DO: Use `<PROD_BOT_ROOT>`, `${PROD_DATA_DIR}`, `<PROD_SSD_UNC>`, `HOST-NAME`, "server-machine".
- DON'T: Put a real hostname, IP, UNC path, drive path, hardware/vendor/model name or credential
  into any tracked file, commit message included. Checked by `repo_rules.py infra`; add every new
  real name to the local denylist (and the CI secret).
- A plan mostly about the NAS/hosting setup stays local and gitignored (exception to Rule 15).
- OK: in-game and Discord identifiers (clan/player tags, guild/channel ids) are public data.
- WHY: The owner keeps hosting details out of a repo that is or may become public.
- Editor risk: the Claude Code VS Code extension auto-attaches the focused file to chat context,
  bypassing `.claudeignore` and deny rules (anthropics/claude-code#52419, open as of 2026-08).
  Never leave `.env` or another credential file focused in a window with Claude Code chat open.

### 18) Never open the PROD SQLite database over the network share
- The DBs run in WAL mode; WAL's shared-memory index and byte-range locks **do not work over
  SMB**. A connection from Windows and the bot on the NAS see incoherent WAL state. `mode=ro` does
  not help: a read-only connection still takes part in the WAL index. 2026-09-05: read-only
  queries over SMB while PROD ran corrupted `clashcontrol.db` ("database disk image is malformed")
  and took PROD down until restored.
- DO instead: analyse the PROD copy synced to DEV (`c:\python\ClashControl\data\`; that is what
  "check the PROD DB" means); for fresh data run `sqlite3` on the NAS itself or open a plain file
  copy. Same for `clashcontrol_history.db` and every tool (DB browsers, IDE plugins).
- Only with PROD confirmed stopped, and only after Rule 5's confirmation for that access: a direct
  connection with `PRAGMA locking_mode=EXCLUSIVE` (fails cleanly if PROD still holds the file), or
  read-only with `?mode=ro&immutable=1`. Keep it short: a whole-file `quick_check` under the lock
  blocks PROD's restart for minutes; verify a copy instead.
📖 Cookbook Pitfalls 62, 63, 64.

### 19) A credential must never be renderable — mask it at the type
- DO: Mark each secret field of a dataclass `field(repr=False)` **and** give the class an explicit
  `__repr__` that renders `<set>`/`<empty>`. Mask to a constant: no length, prefix or suffix.
- DO: Keep the secret list on the class (`_SECRET_FIELDS`, `clashcontrol/config.py`) and pin it
  with a test that derives from it (`tests/unit/test_config_secret_masking.py`).
- WHY: Secrets leak through paths nobody wrote on purpose: traceback frame locals, `%s`/f-strings,
  test output (2026-09-07: an unrelated assertion failure printed PROD's Discord token and CoC
  password via `BotConfig`'s generated `__repr__`).

---

## Coding rules

### 3) Single source of truth: CACHE only
- DO: Use `CACHE.*` for all runtime data. DON'T: Create shadow dicts/lists outside CACHE.
- DO: Preserve unknown keys when updating dict structures in CACHE (Pitfall 7).
📖 [CODE_STRUCTURE.md](clashcontrol/docs/CODE_STRUCTURE.md) § Cache Management.

### 4) Search before creating
- DO: Search the codebase for an existing implementation before adding a helper. DON'T: Create
  near-duplicates.

### 6) i18n: no hardcoded user-facing strings
- DO: `t('key', ...)` for every Discord-visible text: ephemeral/DM pass `user_id` and `guild_id`,
  public pass `guild_id`.
- DO: Add every new key to **every** file in `clashcontrol/translations/` in the same edit (checked
  by `repo_rules.py i18n-keys`). Edit them as text next to a related key, never by
  `json.load` → `json.dump` (that rewrites the hand-formatting into an unreviewable diff).
- DO: When a change alters an English string's meaning, port it to German in the same pass;
  wording-only tweaks the owner asks for in one language stay there.
- DO: Discord permission names in user text are quoted, in Discord's exact client label for that
  language (Latin uses English), rendered with `bot_permissions.perm_label(perm, guild_id=,
  user_id=, scope=)`: `scope="server"` for role permissions, default `"channel"` for one channel.
  Never hard-code a name; the client (Server Settings → Roles) is the reference, not the help center.
📖 [DISCORD_PERMISSION_LABELS.md](clashcontrol/docs/DISCORD_PERMISSION_LABELS.md) (verified tables;
guarded by `tests/unit/test_config_audit.py::TestPermissionNames`).

### 7) Discord interaction lifecycle and button safety
- DO: Modal submit: `defer()` then `followup.send()`.
- DO: Multi-step flows edit ONE message in place; never leave a stale prompt next to a new one.
- DO: A callback that writes to the DB before its first response acknowledges first (`defer()`),
  then writes, then edits (`edit_original_response()`): a sync write can queue behind the cycle's
  war writes and miss Discord's 3 s deadline (reference: `_ack_cwl_dm_click()`, `ui_cwl_roster.py`).
- DO: Guard every side-effecting callback against a double click: session-scoped views use
  `claim_action()` / `release_action()` / `lock_buttons()` / `unlock_buttons()` from
  `clashcontrol/ui_common.py` (Cancel buttons claim too) and are listed in
  `tests/discord/test_ui_double_click_guards.py`; persistent DynamicItems re-check persisted state.
- DON'T: Call `response.send_message()` after the response was consumed.
📖 Pitfalls 4, 41, 49, 51; [CODE_STRUCTURE.md](clashcontrol/docs/CODE_STRUCTURE.md) § Discord.py Patterns.

### 8) Select dropdown persistence
- DO: When rebuilding a select, set `default=True` on the selected option (no `default_values` for
  string selects). Pitfall 1.

### 9) External API calls through cache_manager only
- DO: All Discord/CoC API calls go through the cache_manager wrappers / cache objects, never
  directly from business logic. 📖 [RATE_LIMITING_IMPLEMENTATION.md](clashcontrol/docs/RATE_LIMITING_IMPLEMENTATION.md).

### 10) discord.py modal pattern
- DO: `class MyModal(discord.ui.Modal, title="..."):` with fields as class attributes, each
  `discord.ui.Label(text=..., component=discord.ui.TextInput(...))`. Translate per instance in
  `__init__`: `super().__init__(title=t(...)[:45])`, then `self.field.text = t(...)`.
- DON'T: Create TextInputs in `__init__`, or use `TextInput(label=...)` (deprecated in 2.7, and
  never translatable). Label texts over 45 characters break the whole modal (Pitfall 66).

### 11) Database access through db_manager only
- DO: `CACHE.db_manager.*`. DON'T: Raw SQL or sqlite access in runtime modules.
📖 [DATABASE_ARCHITECTURE.md](clashcontrol/docs/DATABASE_ARCHITECTURE.md).

### 12) DB operations must be idempotent
- DO: `INSERT OR IGNORE`, `CREATE TABLE IF NOT EXISTS`; migrations must survive a re-run.
- DO: DDL on a newly added column (index, constraint) goes right after that column's
  `_add_column_if_missing()` call, never right after the table's `CREATE TABLE IF NOT EXISTS`:
  on an existing DB that is a no-op, the column doesn't exist yet, and the whole DB init aborts
  (2026-08-15: the bot could not start).
📖 [DATABASE_ARCHITECTURE.md](clashcontrol/docs/DATABASE_ARCHITECTURE.md) § Migration Principles.

### 13) Documentation links: relative Markdown links
- DO: Link other docs and files with relative Markdown links (`[CODE_STRUCTURE.md](CODE_STRUCTURE.md) § Section`);
  code identifiers stay in backticks. `repo_rules.py doc-links` fails on a link to a missing file.
- `plans/implemented/` and `clashcontrol/docs/history/` are frozen records: their links describe
  the tree as it was and are not checked.

### 14) DB rows: named column access
- DO: `row_factory = aiosqlite.Row` / `sqlite3.Row`, then `row["column"]`; alias aggregates
  (`COUNT(*) AS cnt`).
- DON'T: Use `row[N]` on DB rows. Positional access read `created_at` as `coc_role_enabled` after
  an `ALTER TABLE` (always True, re-enabling disabled features). Under an explicit SELECT list the
  risk moves to edit time (add a column, every index shifts), so the rule still applies.
- The rare legitimate case (PRAGMA output, a one-column SELECT, a parameter tuple) carries an
  inline `# positional-ok: <reason>` marker; `repo_rules.py row-index` enforces it. A fixed
  function gets a structural regression test (`tests/unit/test_cwl_dm_refs_column_order_immunity.py`).

### 17) Bump `BOT_BUILD` on every shipped code change
- DO: Increment `BOT_BUILD` in `QBcore.py` by one for any change to a `.py` file that ships (the
  repo-root modules or anything under `clashcontrol/`, scripts and MCP included), once per batch
  you hand over, and name the build in the changelog entry. Checked by `repo_rules.py bot-build`.
- DON'T: Touch `BOT_VERSION` (the owner's release number), or renumber/reuse builds. No bump for
  docs/tests only.
- WHY: Deployment is a file copy, so "committed" says nothing about "running". The startup line
  `Version: X.Y.Z  build N  src <fingerprint>` identifies the running code; the fingerprint hashes
  the shipped sources, so the same build with a different `src` means a missed bump: trust the
  fingerprint. Read that line before analysing any log.

---

## Docs, plans and tracker

### 15) Keep docs, plans and tracker items current
A stale doc is a bug: it misleads every tool that follows it.

**15a. Docs.** Update anything documented (here or in `clashcontrol/docs/`) in the **same** change,
never as a follow-up; a significant feature or refactor gets a doc or section. Never leave a
reference to something you moved or renamed. Docs describe the current system; dated decisions and
superseded designs go to `clashcontrol/docs/history/`, not into the current doc. List a new doc in
[clashcontrol/docs/README.md](clashcontrol/docs/README.md). Also in the same change: a changed `/`
command updates its `/help` entry (`help()` in `QBdiscordcmds.py`) and [README.md](README.md)'s
command list; a new kind of stored personal data updates the Privacy Policy
(`activity/client/public/privacy.html`, bump "Last updated", ship with the client's `deploy:prod`).

**15b. Plans.** Every implementation plan for this repo is saved in `plans/` at the project root,
as `plans/tracker-NNNN-short-slug.md` (4 digits) for a tracker item, else `plans/short-slug.md`,
never only in a tool's private location (e.g. `~/.claude/plans/`). After a plan-mode approval, the
very next action is writing that file, every time. When fully implemented (code complete, tests
green, committed), `git mv` it to `plans/implemented/` in the same turn.

**15c. Tracker items.** Never set an item `implemented` without posting at least one manual test
case (`tracker_add_testcases`, or `POST /api/tracker/items/{n}/testcases` with
`{"cases": [{"environment": "PROD"|"DEV"|"BOTH", "description": "...", "priority": "HIGH"|"MEDIUM"|"LOW"}]}`)
before or with the status change: that is what moves the item to `testing`. Adding appends;
remove a case only when a later change made it obsolete (`tracker_remove_testcases` with a reason).
A PASS on PROD with the build under test also signs off the same DEV case (mark it passed, cite the
PROD evidence in a comment; owner's rule, 2026-12-12), unless the case only makes sense on DEV.
📖 [BUG_FEATURE_TRACKER.md](clashcontrol/docs/BUG_FEATURE_TRACKER.md) § Runbook.

---

## Workflow

### Deploys, PROD and the owner
- **The owner deploys and restarts the Python bot** on DEV and PROD, never you; don't offer it even
  when a fix only takes effect after a restart: say a deploy is needed and stop.
- Committing finished, tested work needs no permission; **push only when asked**. Every other
  PROD-affecting action (an Activity `deploy:prod`, a migration, a restart, a secret) needs the
  owner's explicit go for **that** action; a bug fix that turns out to need one is not
  pre-authorised. Never report "fixed" while it isn't live.
- **Deploying the Activity** means both halves, both under `activity/`: the Pages client and the
  Worker (`npm run deploy:dev` / `deploy:prod` in each). Check whether `activity/server/src/`
  changed since its last deploy even when asked for "the frontend": a stale Worker fails silently
  in the UI. DEV needs no confirmation, PROD always does. Record the URL wrangler prints in the
  changelog entry. 📖 [activity/README.md](activity/README.md).
- **DEV's `data/` and logs are a copy of PROD** (back up PROD → copy to DEV → deploy PROD), not a
  live process. `Starting ClashControl in PROD|DEV mode...` says where a log line ran. Features are
  tested on PROD, so a DEV log without a test's traces proves nothing.
- **Re-check before stating state.** Run `git status` / `git log --oneline -1` before any claim
  about what is committed, and read the PROD log's `Version:` line before any claim about what is
  deployed; never cite a value you haven't read in this turn. For tracker comments and changelog
  entries that cite a commit: commit first, read the hash from the output, then write the text
  (2026-12-13: two comments cited invented hashes).
- **One-off PROD data fixes with heavy reads:** a read-only `generate` step against the synced
  copy on DEV writes a file; an idempotent `apply` step (explicit columns, PK-keyed, dry run by
  default) runs on the DB machine. A script for the owner to run goes in the project root, never
  embeds real infrastructure (Rule 16), and is deleted after use.

### Git and parallel sessions
- The owner runs several agent sessions on this tree at once: `git status` can show changes you
  didn't make. Don't revert or "fix" them; flag them.
- Stage exact paths, never `git add -A` / `git add .`, and read the staged list before committing.
  Never hide git errors (`2>/dev/null`): `git add` aborts entirely if one path fails (e.g. an
  already-staged deletion), and the commit then silently contains only what was staged before
  (2026-12-13).
- Never `git checkout`/`git switch` another branch on the live tree to inspect it: it swaps every
  file under the running IDE, bot and multi-GB `data/`. Use `git diff a b`, `git show ref:path`
  or `git worktree add`.

### Working style
- Prefer minimal diffs and existing patterns; prefer editing one message over many ephemerals.
- **Several tracker items in one request:** assess each first (what it can reuse, what the data
  can't support) and come back with options; the owner routinely merges, redirects or drops
  tickets at that point. A free-text scope answer beats a picked option label.
- **Remove a cost before relocating it.** Before moving expensive work (to the sleep window, a
  thread, another schedule), ask why it exists at all and say which option is elimination and which
  relocation. The sleep window is when users interact: a relocated stall is still a stall.
- **Before touching a file**, check [backlog.txt](backlog.txt) for an item deferred to "the next
  time this code is touched"; if your change lands there, fold it in and remove the entry.
- **Patch scripts in Git Bash:** a heredoc mangles backslash escapes even when quoted (`"\\n"`
  became a newline, `r"\b"` a 0x08 byte). Write scripts with backslashes or triple quotes to a
  file and run that; after byte-level edits scan for control bytes.
- **DEV machine hardware:** the DEV PC has a confirmed, progressing CPU fault (crash dumps
  2026-09-12, events up to 2026-10-09). If something dies unexpectedly on DEV, check the Windows
  System log (WHEA-Logger, BugCheck with volmgr 162) before hunting a code cause; Kernel-Power 41 /
  EventLog 6008 alone is benign here (Fast Startup).
- **NAS PostgreSQL** (benchmark only; the bot stays on SQLite): real details live in the gitignored
  `clashcontrol/docs/POSTGRESQL_NAS.md`. Update it with every new finding, no passwords, never
  `git add -f` it. Its data directory is a symlink: after a PostgreSQL package or NAS OS update, ask
  the owner to run that file's "Package upgrade re-check" first; never copy the cluster directory
  while PostgreSQL runs (backups use `pg_dump`).

### Testing
- **Run tests only through `.\run_tests.ps1`**, never a hand-built pytest command (it encodes the
  deselects). Extra filters as trailing args: `.\run_tests.ps1 -k my_test`.
- While iterating: `.\run_tests.ps1 -Changed` (tests that mention the changed modules plus the
  always-on guard tests; `-Changed -Since origin/main` after committing). Before every commit of a
  finished change: the full `.\run_tests.ps1` (parallel, about a minute; `-Serial` to debug an
  order-dependent failure). Quote the full run's total in the changelog, never a `-Changed` count.
- Keep tests parallel-safe: never write into the source tree (use `tmp_path`), restore every
  process global you change (CACHE, `TranslationManager`, module dicts). A test that fails only in
  the full run depends on what its worker imported earlier: reproduce it alone, fix the cause
  ([TEST_CONCEPT.md](clashcontrol/docs/TEST_CONCEPT.md) § 9).

### Code quality
- Type hints on every new function (specific types, `List[Dict[str, Any]]`, not `list`);
  docstrings with parameters, return value and raised exceptions.
- Comments state the current *why*, briefly. History (dates, incidents, old values) belongs in the
  changelog, a plan or `clashcontrol/docs/history/`, not in the code. Don't delete a comment that
  explains a non-obvious decision; when one becomes wrong, fix it in the same change.
- Wrap Discord calls in `try/except` (`NotFound`, `Forbidden`, `HTTPException`), use
  `discord_retry()` for rate limits, log with context (user id, clan tag), answer users via `t()`.

### Changelog
- Every shipped change gets an entry at the TOP of [changelog.txt](changelog.txt), unasked.
- Marker `YYYY-MM-DD (N)`: today's date; **`N` restarts at (1) every day** (read it literally; the
  file has drifted before and must not be used to re-derive the rule). Name the build: `Build N.`
- A few lines: what changed and why, the files, the full-suite test total. Analyses and incident
  stories go to the plan or tracker item, and the entry points there. Entries before 2026-10-01:
  [history/changelog-2026-02-to-2026-09.txt](clashcontrol/docs/history/changelog-2026-02-to-2026-09.txt).

---

## Quick reference

- User text → `t('key', user_id=..., guild_id=...)`. CoC clan → `await CACHE.coc_clan_cache.get_clan(tag)`;
  current war → `await CACHE.get_current_war_from_api(tag)`; DB → `await CACHE.db_manager.*`.
- Clickable slash command in text → `command_mention("registration")` (`QBdiscocmdshelper.py`) as a
  `t()` placeholder, never a hardcoded `` `/cmd` ``; only slash commands (type 1) are in the id map
  (tracker #0130).
- War file lifecycle → [WAR_FILE_MANAGEMENT_RULES.md](clashcontrol/docs/WAR_FILE_MANAGEMENT_RULES.md).
- New loop over stored guild config that acts on Discord → skip absent guilds with
  `is_guild_absent(guild_id)` (`guild_presence.py`), never treat "presence unknown" as absent; a new
  per-guild table must be covered by the 30-day absent-guild purge (FK to `guild_config` with ON
  DELETE CASCADE, or `purge_guild_rows_sync()`) (tracker #0154).
- New automation that posts or assigns roles → declare its permissions in `bot_permissions.py`
  and call `warn_missing_permissions(interaction, features={...})` at every entry point that
  enables it (listed in `tests/unit/test_bot_permissions.py::TestEntryPointsCallTheCheck`). Warn,
  never block (tracker #0150).
- Install permissions → `INSTALL_PERMISSIONS` (`bot_permissions.py`) must match the Developer
  Portal settings of both apps; change both in one step (tracker #0151).
- Paging select with "Load more…" entries → `ui_common.select_page_bounds(offset, total)`; the
  navigation entries count toward the 25-option limit.
- Tutorial content → a step in `tutorial.py` `STEPS`; real screens only via `tutorial_flows.py`.
- New `/setup` check → a step in `config_audit.STEPS` (cache-only `check` + `detail`; problems via
  `StepDetail.problem`) — [plan](plans/implemented/tracker-0151-setup-config-audit.md).
- A failure that repeats every cycle and only a guild admin can fix (403, deleted channel) →
  `log_throttled()` naming guild, channel and missing permissions
  (`describe_channel_for_log()`, or `discord_retry(..., channel=, required_perms=)`); role changes
  go through `assign_role_to_member()`/`remove_role_from_member()`, which skip roles Discord will
  refuse. In `_sync_roles_for_user_impl()` role systems only vote; a role any system wants is never
  removed (tracker #0150, #0156).
- Custom emoji → `BotEmojis.X` (`emojis.py`), an application emoji: master art in
  `clashcontrol/icons/`, an `emoji_manifest.json` entry, a `BotEmojis` fallback, then
  `npm run build:emoji` in `activity/client` (commit the WebP). Buttons use `emoji=`. 📖 [plan](plans/implemented/app-emoji-migration.md).
- New Town Hall level → bump `MAX_TH_LEVEL` (`constants.py`), add the TH emoji as above
  (`tests/unit/test_emojis.py` fails until complete), check release notes for new heroes
  (`hero_emoji_map`) and rule changes, verify a real player on DEV. 📖 [worked example](plans/implemented/townhall-19-support.md).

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
