# Town Hall 19 support — complete to-do list

**Status:** IMPLEMENTED 2026-12-05 (Build 209). A1-A3, B, C, F1/F2 done; icon verified on DEV via /whois. Part E checked against the official release notes 2026-12-05 (no code change needed). Not verified: remaining D-items (register/poll/war with a real TH19 account on PROD, incl. coc.py parsing), F7 tracker test case (no tracker item known).
**Analysed:** 2026-12-05, whole repo (`*.py`, `activity/`, `clashcontrol/docs`, README, translations, tests).
**Method:** repo-wide search for `town_hall`, `townhall`, `TH_lvl`, `th_level`, `TH{nn}`, `BotEmojis.THxx`, `18`
near TH context, hero/equipment tables, docs mentioning TH ranges.

## Summary

ClashControl has **no per-TH data tables** (no hero caps, no TH→league maps, no max-TH constant).
TH level is read from the CoC API as a plain integer and stored/sorted/displayed generically, so a
TH19 player already flows through registration, war storage, leaderboards, CWL roster and the
Activity **without code changes**. What is genuinely TH-specific is small:

1. **The TH emoji set stops at TH18** (the only hard gap — everything else degrades visibly).
2. **One hard-coded "18" in the CWL skill-factor debug output.**
3. **Stale docstrings/comments** that name 16/17/18 as the maximum.
4. **Verification** that the CoC API / `coc.py==4.0.0` return TH19 players cleanly (new heroes/equipment).

If TH19 also introduces a new hero, new equipment or new war mechanics, see Part E.

---

## Part A — Required changes (functionality)

### A1. Add the TH19 emoji (application emoji pipeline) — REQUIRED
Without it, every place that renders a TH icon falls back to plain text (`[TH19]` / `TH19`) and the
Activity shows no icon (`th_icon_url(19)` returns `None`).

- [ ] **A1.1 Master art:** create `clashcontrol/icons/TH19.webp` (same format/size as `TH18.webp`; all
      `TH01–TH18.webp` live in `clashcontrol/icons/`). Needs the in-game TH19 image — must be sourced
      by the project owner.
- [ ] **A1.2 Manifest:** add an entry after `TH18` in `clashcontrol/icons/emoji_manifest.json`:
      `{"attr": "TH19", "name": "TH19", "source": "TH19.webp"}` (keep order: TH18 → TH19 → heroes).
- [ ] **A1.3 `BotEmojis` fallback line:** add `TH19 = ...` after `TH18` (`clashcontrol/emojis.py:92`).
      There is no hand-uploaded guild emoji for TH19, so use a unicode fallback like `GPLUS`/`CWL_BENCH`
      do (e.g. `"🏰"`) — **not** a made-up `<:TH19:id>`. Tests enforce manifest ↔ `BotEmojis` parity.
- [ ] **A1.4 Generate the upload asset:** `cd activity/client && npm run build:emoji` →
      writes `clashcontrol/icons/emoji/TH19.webp` (35 files currently in `icons/emoji/`). Commit it.
      Per Quick-reference "Custom emoji/icon" rule in `.github/copilot-instructions.md`.
- [ ] **A1.5 Startup upload:** nothing to code — `ensure_application_emojis()` uploads missing manifest
      entries in the background on the next bot start (DEV first, then PROD). Check log lines
      `[EMOJI] Resolved N/M` and `[EMOJI] Uploaded 1/1`.
      Check the app-emoji quota is not exhausted (Discord caps application emojis; ~37 are in use).
- [ ] **A1.6 Update stale comment** in `clashcontrol/emojis.py` (`ensure_application_emojis` docstring says
      "a first start with ~34 uploads") — only if the count claim is touched; otherwise leave (comment-preservation rule → prefix `OUTDATED`).

### A2. Consumers of the TH emoji — verify only (all use `getattr(BotEmojis, f"TH{th:02d}", fallback)`; no edit needed once A1 is done)
Confirm in DEV with a real TH19 player that each renders the icon, not the fallback text:
- [ ] `QBdiscordcmds.py:4945` — `/whois` player report header
- [ ] `QBdiscordcmds.py:5195`, `:5236` — `/list` player lines (cached-TH path and live path)
- [ ] `QBhelperfunctions.py:847` — war lineup emoji row (`_build_lineup_row`, counts per TH)
- [ ] `QBhelperfunctions.py:1236`, `:1260` — CWL info / roster TH emoji
- [ ] `QBhelperfunctions.py:4058` — leaderboard `_th_emoji()`
- [ ] `QBhelperfunctions.py:7509` — TH emoji in war/CWL messages
- [ ] `clashcontrol/emojis.py:127` `th_icon_url()` → `clashcontrol/web_bridge.py:762` →
      `activity/client/src/enrollmentBoard.ts:1155-1166` (Activity CWL board badge; falls back to plain number if icon missing)

### A3. Hard-coded "18" in CWL skill-factor debug output — REQUIRED
- [ ] `QBhelperfunctions.py:1789` and `:1813` call `_th_skill_fn(_th, 18, ...)` and print `vs18: N%`.
      This is "skill-adjusted 3★ chance against the current top TH". Change `18` → `19`
      (preferably a named constant, e.g. `MAX_TH_LEVEL = 19` in `clashcontrol/constants.py`, so the next
      TH bump is a one-line change) and change the label `vs18:` → `vs19:` (or derive from the constant).
      It is a debug/diagnostic message, not `t()`-translated — confirm by grep before editing.
- [ ] Decide: introduce `MAX_TH_LEVEL` constant (recommended; also usable in A4/B-items) vs. just edit the literal.
      Search-before-create (Cardinal Rule 4): no such constant exists today.

---

## Part B — Stale documentation in code (no behavior change)

Per the comment-preservation rule, do not rewrite old comments; add an `OUTDATED`-prefixed note or
make the minimal factual edit where the claim is a docstring parameter range.

- [ ] `QBwarsim.py:310-311` — `th_star_probabilities` docstring: "town hall level (1–16)" → "(1–19)".
      (Already stale for TH17/TH18, so fix to 19 now.)
- [ ] `QBwarsim.py:381` — `compute_player_skill_factors_from_attacks` docstring example mentions
      "against TH18" (a historical worked example — leave as is; optionally note it is an example).
- [ ] `QBcsvhandling.py:123` — `TH_lvl (int): Townhall level (0-18, 0=unknown)` → `(0-19, 0=unknown)`.
- [ ] `clashcontrol/formatting.py:806` — comment "Sort TH levels in descending order (TH18 first)" → "(highest TH first)".
- [ ] `clashcontrol/QBdiscocmdshelper.py:4203` — docstring example `"th_level": 18` in the
      `format_clan_management_message` player-dict sample, and the `✅ 18` / `❌ 18` example lines above it. Cosmetic; optional.
- [ ] `QBhelperfunctions.py:4408` — `W_TH = 2   # "17" max`: width is still
      correct for 19 (two digits). Optionally change the comment to `"19"`; **no width change needed**.
- [ ] `clashcontrol/docs/TEST_CONCEPT.md` — `QBwarsim` row says "boundary TH levels"; examples use TH14–16.
      Optional: add TH19 as the upper boundary example once the boundary test (C2) exists.

## Part C — Tests

Existing suite has no test asserting "max TH = 18", but emoji parity tests will fail the moment
A1.2 and A1.3 are not done together.

- [ ] **C1.** `tests/unit/test_emojis.py` — add `th_icon_url(19) == emoji_cdn_url(BotEmojis.TH19)`-style case. Note
      `BotEmojis.TH19` is a unicode fallback (no CDN URL) until uploaded, so `emoji_cdn_url()` returns `None`
      for it → assert `th_icon_url(19) is None` before upload / resolved URL after `_resolved` is filled
      (see `tests/unit/test_application_emojis.py` for how resolution is simulated).
- [ ] **C2.** `tests/unit/test_warsim_edges.py` / `test_warsim_coverage.py` — add `th_star_probabilities(19, 18)`,
      `(19, 19)`, `(18, 19)`, `(19, 16)` cases: sums to 1.0, no negatives, matches the diff table
      (the model depends only on `attacker_th - defender_th`, so these must equal the existing diff rows).
- [ ] **C3.** `tests/unit/test_formatting_modes.py:223-235` — add a TH19 player to the "grouped by TH" test and assert
      `TH19:` is listed before `TH17:`/`TH12:`.
- [ ] **C4.** `tests/unit/test_csv_handling*.py` — a `townhall: 19` member round-trips through the CSV/stats path
      (`QBcsvhandling.py:205-252`, `:301`, `:480`).
- [ ] **C5.** Emoji parity tests (`test_application_emojis.py`, `test_bench_emoji_consistency.py`) — run and confirm they
      still pass with the new manifest entry + `BotEmojis.TH19` + `icons/emoji/TH19.webp`.
- [ ] **C6.** If `MAX_TH_LEVEL` is introduced (A3): one test asserting a `BotEmojis.TH{MAX_TH_LEVEL:02d}` constant and a
      manifest entry exist for it, so the next TH release fails CI until the emoji is added. **This is the real guard
      against repeating this task.**
- [ ] **C7.** Run `.\run_tests.ps1` (never raw pytest); quote the whole-suite total in the changelog.

## Part D — Verification against the live CoC API (manual / DEV)

- [ ] **D1.** `coc.py==4.0.0` (`requirements.txt`): confirm a TH19 player/clan-member/war-member deserializes without
      error and `town_hall == 19`. Check the library's changelog/PyPI for a release that adds TH19 data
      (new hero/equipment/troop names). If parsing fails or warns, bump `coc.py` and re-run the suite
      (check `[UNMAPPED]`-style warnings in the log).
- [ ] **D2.** Real TH19 player through: `/register` (`QBdiscocmdshelper.py:1289`, `ui_registration.py:1328`),
      periodic poll (`coc_cache.py:662/853`, `cache_manager.py:2130`), `/clan management`
      (`ui_clan_management.py:118`, `QBdiscocmdshelper.py:3117`, `:4303-4399`), CWL roster board
      (Activity badge + sort by TH, `enrollmentBoard.ts:261/273`).
- [ ] **D3.** Real war with TH19 members: war-attack rows carry `th_level`/`defender_th`
      (`db_manager`, `QBcsvhandling.py:232/252/480`); both columns are plain INTEGER — **no schema migration needed**
      (checked: `th_level INTEGER NOT NULL`, `defender_th INTEGER NOT NULL DEFAULT 0`, no CHECK constraint, in `db_manager.py`).
- [ ] **D4.** War prediction/CWL sim (`QBwarsim.py:208-229`, `:525-544`, `:722-740`): TH19 attacker vs TH17/18 defenders
      yields sane star probabilities (diff table is TH-relative, so TH19 vs TH16 → "diff ≥ +3").
- [ ] **D5.** Layout: `TH` columns are 2 wide everywhere (`formatting.py` `("TH", 2)`, `W_TH = 2`) — 19 fits. Eyeball one
      leaderboard + one CWL table in each mode; no widening expected.

## Part E — Only if TH19 brings new heroes / equipment / war rules (check release notes first)

I did not assume anything about what TH19 adds. Check and act on whichever applies:

- [x] **E1. New hero:** `QBdiscordcmds.py:5244` `hero_emoji_map` (currently King, Queen, Warden, Royal Champion,
      Minion Prince, Dragon Duke). An unmapped hero shows `⚔️` and logs `Unmapped hero found: …` — non-fatal.
      To support: add `BotEmojis.HERO_xx` (`emojis.py` + manifest + master art in `clashcontrol/icons/` +
      `npm run build:emoji`), add to `hero_emoji_map`, and decide whether `hero_sum` ordering stays sensible.
      Also check the Builder-Base hero skip list (`["Battle Machine", "Battle Copter"]`) is unaffected.
- [x] **E2. Changed attacks per war member / war sizes / CWL rules:** none of this is TH-keyed in the code
      (`attacks_per_member` is read from the API), but re-read `clashcontrol/docs/COC_GAME_MECHANICS.md` if the update changes war rules.
- [x] **E3. New league tiers:** `QBwarsim.get_league_star_probs` league table is keyed by league name, not TH, and is refreshed
      each CWL season from clashspot (see commit "Update CWL league star probabilities…"); no TH19-specific work.
      Consider whether the TH-diff deltas (`_th_star_probs_by_diff`) still hold when a fresh top TH gives a larger
      power gap — data question for the project owner, not a code bug.

### Part E result (2026-12-05, official notes: supercell.com/en/games/clashofclans/blog/release-notes/the-clash-of-titans-update-is-rolling-out/)
- E1: **no new hero** (Dragon Duke is the newest, already mapped); hero max levels rise (King/Queen 115, MP 100, GW 90, RC 60, DD 30) — plain numbers, no width issue. **No new equipment** (only a Frost Flake damage buff). New pet level (Angry Jelly 15) — bot doesn't read pets.
- E2: page says nothing about war sizes, attacks per member, CWL schedule/rules or Clan Capital rules. New: Squads (TH8+), Heroic Spell, Town Hall troops (profile-only), Spiky/Firecracker Tower, Guardian Shrine — none read by the bot. Ranked trophies reset into Ranked Medals each tournament — bot never reads `.trophies`.
- E3 (data question, no code): Ranked Battle Modifiers for CWL Titan I/II/III and CWL Legend rose by up to 5 percentage points, which may shift real CWL 3-star rates. `get_league_star_probs` is refreshed per season from clashspot; re-check it after the next refresh.
- Still unknown (only a real TH19 account shows it): whether `coc.py` 4.0.0 parses TH19 players with no warnings.

## Part F — Release hygiene (project conventions)

- [x] **F1.** Bump `BOT_BUILD` in `QBcore.py` by one (Cardinal Rule 17) — Python files change (A3, B). Do **not** touch `BOT_VERSION`.
- [x] **F2.** `changelog.txt` entry at the top: today's `YYYY-MM-DD (1)` (N restarts at 1 per date), "Added: Town Hall 19 support …",
      files touched, whole-suite test total, `Build N.`
- [x] **F3.** Docs (Cardinal Rule 15): README / `clashcontrol/docs` currently list **no** TH range, so no doc edit is
      required beyond Part B. If `MAX_TH_LEVEL` is added, mention it in `clashcontrol/docs/CODE_STRUCTURE.md` (constants section)
      and add a short "When a new Town Hall level ships" checklist (this plan, condensed to ~6 lines) to
      `.github/copilot-instructions.md` Quick reference.
- [ ] **F4.** Privacy policy (`activity/client/public/privacy.html`): **no change** — no new personal data stored.
- [ ] **F5.** Translations: **no change** — no user-facing text keys involved (TH shown as emoji + number). Skip the 5-language parity step
      unless E1 introduces a new hero name string (it does not today; hero names come from the API).
- [ ] **F6.** Deploy order: DEV bot restart (uploads emoji) → verify D-items on DEV → user restarts PROD themselves
      (never deploy Python bot code). The Activity client/server need **no** redeploy: TH icon URL comes from the bot's
      `/api/cwl/...` payload (`web_bridge.py:762`), and the client has no TH table.
- [ ] **F7.** Tracker: if this traces to a tracker item, post a manual test case before marking implemented
      (e.g. "register/lookup a TH19 account on DEV: `/whois`, `/list`, leaderboard and CWL board show the TH19 icon, not `[TH19]`").
- [x] **F8.** When done: `git mv plans/townhall-19-support.md plans/implemented/`.

---

## Things checked that need NO change (so nobody re-audits them)

| Area | Why it is fine |
|---|---|
| DB schema (`th_level`, `defender_th`, `townhall` columns) | Plain integers, no CHECK/range constraint found; no migration, no Rule 1 hot/history parity work. |
| Sorting by TH (`QBdiscocmdshelper.py:4336-4337`, `QBdiscordcmds.py:5302`, `enrollmentBoard.ts:261-273`, `formatting.py:806`) | Numeric descending sort; 19 > 18 works. |
| Table column widths (`formatting.py` modes, `W_TH`, `{th:>2}`) | 2 digits already reserved. |
| Defaults `townhall` = 13 in `QBwarsim.py` / `QBhelperfunctions.py:1579-1616` | Fallback for *missing* data, not a cap. |
| `QBwarsim._th_star_probs_by_diff` | Depends only on attacker−defender difference; open-ended at ±3. |
| `coc_cache.py`, `cache_manager.py`, `web_bridge.py`, `ui_*.py` | Copy `member.town_hall` through unchanged. |
| Activity client (`types.ts` `th_level: number \| null`, badge code) | Number-typed; icon comes from server URL, degrades to digits. |
| Translations, privacy policy | No TH-specific strings or data categories. |

## Suggested implementation order

1. A1 (art + manifest + `BotEmojis` + `build:emoji`) → run emoji tests.
2. A3 (+ `MAX_TH_LEVEL` constant and its C6 guard test).
3. Part B comment/docstring fixes.
4. C2–C4 tests, `.\run_tests.ps1`.
5. F1/F2 (build bump + changelog), then DEV restart and Part D verification.
6. Part E only after reading the official TH19 release notes.
