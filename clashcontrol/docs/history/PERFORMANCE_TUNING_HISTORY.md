# Performance Tuning — History

Superseded sections moved out of `PERFORMANCE_TUNING.md` (2026-12-13). Kept for the reasoning;
do not apply the policies below, they were withdrawn. Current state: `../PERFORMANCE_TUNING.md`.

### Step 1 (build 12): collection moved onto our schedule — necessary, not sufficient

> **Superseded in part by build 14 — read the next section too.** This step was written on the
> premise that the garbage "cannot be designed away, so the only lever is which sweep runs
> when." That premise was **wrong**, and the two numbers below marked *(dev)* are simulation
> figures that PROD later falsified. **The policy itself (`gc.disable()` + per-cycle
> `gc.collect(1)`) was withdrawn 2026-09-08** — see § "`gc.collect(1)` per cycle is a promotion
> pump". Kept as history only; do not quote its cost figures or re-apply the policy.

coc.py's war graph is cyclic by construction (`WarClan._war`, `ClanWarMember.war`/`.clan`,
`WarAttack.war`/`.member`), so refcounting cannot free a war *as coc.py hands it to us* —
matching PROD's observed `collected=320,701` / `273,627`. What this step got wrong was
concluding that therefore the garbage is unavoidable. It is avoidable: see build 14.

The policy, in three parts:

| When | What | Cost |
|---|---|---|
| Startup | `gc.freeze()` the loaded caches, then `gc.disable()` | one-off |
| **Every cycle** | `gc.collect(1)` in `_post_cycle_cleanup()` | *(dev est. 0.018s — **PROD measured 2.050s**, see below)* |
| **Nightly** | `unfreeze -> full gc.collect() -> freeze`, in the maintenance window | the only full sweep the process runs |

The per-cycle collect is young-generation only, and that is sufficient *because* automatic
collection is off: with nothing being promoted on CPython's schedule, the entire war
population is still young when the cycle ends, so a young-only collect reclaims all of it
without ever walking the long-lived heap. Simulated over 14 cycles *(dev)*: RSS flat
(116 -> 120 MB), 311,448 objects reclaimed per cycle, nightly sweep then finding 1,064 objects.

**On PROD it cost 2.050s, not 0.018s** — 508,769 objects at ~240K objects/s. The estimate was
70x optimistic because it extrapolated from dev instead of applying this document's own
finding that the server-machine is memory-latency bound. Stalls did drop from 6 per cycle to
1, which is real; but a 2s stall once per cycle is still a 2s stall, and the sleep window is
not a safe place to hide one (the bot is idle then, which is when users interact with it).
That is what build 14 fixes.

**The sleep window is not a safe place to hide a pause.** An early version of this fix put the
full collect there, reasoning that no cycle work is waiting. That is wrong: the bot is *idle*
during the sleep window, which is exactly when a user is most likely to be interacting with
it. Only the nightly maintenance window is genuinely free, because `db_maintenance_mode`
already blocks Discord commands. Relocating a stall is not the same as removing one.
*(Caveat, 2026-12-13: `nightly_db_maintenance()` clears `db_maintenance_mode` before it
returns, so the nightly GC sweep in `run_nightly_maintenance_routine()` actually runs with
commands unblocked.)*

**Freezing is the wrong tool for churn.** `gc.freeze()` is excellent for the large static
caches — it makes a full collect measurably free (0.056s -> 0.000s over 1M objects), which is
why the startup freeze exists. It is wrong for the per-cycle war population, which is rebuilt
every cycle: freezing that would make its garbage permanent, which is the pile-up the policy
exists to avoid.

Escape hatch: `GC_AUTOMATIC=1` restores CPython scheduling.
