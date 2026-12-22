# Tracker #0167: gen-2 GC pauses from the current-war rows

**Status:** implemented in Build 238, waiting for PROD measurement.

## Finding

`CACHE.temp_war_stats` holds one dict per player of every running war of every polled clan:
~340 clans after a restart, ~28,000 after a day, then level. That is ~700,000 of the 737,621 live
dicts in the 45 h heap census, and the reason for the 2.1-2.5 s gen-2 pauses.

## Decision

First idea (owner-approved): keep rows for tracked clans only and read the temp war file on
demand for the rest. Rejected while implementing: `_war_may_notify()` also passes untracked
clans that have a member with war reminders on, or a watched buddy. Those DMs need the rows
every cycle and would have stopped.

Built instead: keep every clan, store the rows as plain tuples (`clashcontrol/war_rows.py`).
The collector drops such tuples from its lists, so they cost nothing. No feature loses data and
no file is read on demand.

| 28,000 clans x 25 players, DEV | tracked objects | full collection | memory |
|---|---|---|---|
| dicts | 728,001 | 80 ms | 473 MB |
| packed tuples | 37 | < 1 ms | 236 MB |

## Also in Build 238

- CWL overview: both `get_war_summaries_sync()` reads run in a thread (one blocked the event loop
  for 3.05 s). Only the read: `_resolve_war_league()` schedules a task on the loop.
- Clan management panel in a guild without clans: no CoC API lookup with an empty tag; it says
  that a clan must be added first.

## To verify on PROD after 24-48 h

Live objects and gen-2 pauses against 771,574-816,535 objects and 2.1-2.5 s; RSS against
1,450-1,600 MB; a war reminder DM for a member in an untracked clan.
