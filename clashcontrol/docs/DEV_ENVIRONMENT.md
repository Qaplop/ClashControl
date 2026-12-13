# DEV environment notes

Facts about the development machine and tooling that explain odd behaviour. Moved out of
[AGENTS.md](../../AGENTS.md); the rules about PROD access stay there (Rules 5, 16, 18).

## DEV machine hardware

The DEV PC has a confirmed, progressing CPU fault (crash dumps 2026-09-12, events up to
2026-10-09). If something dies unexpectedly on DEV, check the Windows System log (WHEA-Logger,
BugCheck with volmgr 162) before hunting a code cause. Kernel-Power 41 / EventLog 6008 alone is
benign here (Fast Startup).

## Patch scripts in Git Bash

A heredoc mangles backslash escapes even when quoted: `"\\n"` became a newline, `r"\b"` a 0x08
byte. Write scripts that contain backslashes or triple quotes to a file and run that; after
byte-level edits, scan for control bytes.

## Claude Code editor risk

The Claude Code VS Code extension attaches the focused file to the chat context, bypassing
`.claudeignore` and deny rules (anthropics/claude-code#52419, open as of 2026-08). Never leave
`.env` or another credential file focused in a window with Claude Code chat open.

## NAS PostgreSQL (benchmark only)

The bot stays on SQLite; PostgreSQL on the server-machine exists for benchmarks. Real details live
in the gitignored `clashcontrol/docs/POSTGRESQL_NAS.md`: update it with every new finding, no
passwords, never `git add -f` it. Its data directory is a symlink: after a PostgreSQL package or
NAS OS update, ask the owner to run that file's "Package upgrade re-check" first. Never copy the
cluster directory while PostgreSQL runs (backups use `pg_dump`). General lessons:
[POSTGRESQL_LESSONS.md](POSTGRESQL_LESSONS.md).
