"""build_war_payload(): defensive stats via the per-side defender index (tracker #0164).

The index replaced two O(n²) scans per member. These tests pin that the payload is unchanged:
the old scans are kept here as the reference and compared on real coc.py war objects.
"""

import random
from typing import Any, Dict, List, Optional, Tuple

import pytest
from coc import wars  # type: ignore[import-untyped]

from clashcontrol.cache_manager import build_war_payload, prime_war_lazy_properties


def _side(tag: str, opp: str, n: int, apm: int, fill: float, rng: random.Random) -> Dict[str, Any]:
    members: List[Dict[str, Any]] = []
    for i in range(n):
        atts = [
            {"attackerTag": f"{tag}P{i}", "defenderTag": f"{opp}P{rng.randrange(n)}",
             "stars": rng.randint(0, 3), "destructionPercentage": rng.randint(0, 100),
             "order": i * apm + k + 1, "duration": rng.randint(30, 180)}
            for k in range(apm) if rng.random() < fill
        ]
        m: Dict[str, Any] = {"tag": f"{tag}P{i}", "name": f"p{i}", "townhallLevel": 15, "mapPosition": i + 1}
        if atts:
            m["attacks"] = atts
        members.append(m)
    return {"tag": tag, "name": "c", "clanLevel": 10, "stars": 0, "destructionPercentage": 0.0,
            "attacks": 0, "members": members}


def _war(n: int, apm: int, fill: float, seed: int) -> Any:
    rng = random.Random(seed)
    raw = {"state": "inWar", "teamSize": n, "attacksPerMember": apm,
           "preparationStartTime": "20261212T100000.000Z", "startTime": "20261213T100000.000Z",
           "endTime": "20261214T100000.000Z",
           "clan": _side("#AAA", "#BBB", n, apm, fill, rng), "opponent": _side("#BBB", "#AAA", n, apm, fill, rng)}
    war = wars.ClanWar(data=raw, client=None, clan_tag="#AAA")
    prime_war_lazy_properties(war)
    return war


def _reference(member_tag: str, opponent_members: Any) -> Tuple[Optional[Tuple[str, str, int]], int]:
    """The pre-#0164 scans: best = first attack with the most stars; total = sum of stars."""
    best, best_stars, total = None, -1, 0
    for opp in opponent_members:
        for a in (getattr(opp, "attacks", []) or []):
            if a.defender_tag == member_tag:
                total += a.stars
                if a.stars > best_stars:
                    best_stars, best = a.stars, a
    key = (best.attacker_tag, best.defender_tag, best.order) if best else None
    return key, total


def _payload_stats(member: Dict[str, Any]) -> Tuple[Optional[Tuple[str, str, int]], int]:
    b = member["bestOpponentAttack"]
    key = (b["attackerTag"], b["defenderTag"], b["order"]) if b else None
    return key, member["opponentAttacks"]


@pytest.mark.parametrize("n,apm,fill,seed", [
    (50, 2, 0.8, 1), (30, 2, 0.5, 2), (15, 1, 0.9, 3), (5, 2, 1.0, 4), (10, 2, 0.0, 5),
])
def test_defensive_stats_match_reference(n: int, apm: int, fill: float, seed: int) -> None:
    war = _war(n, apm, fill, seed)
    payload = build_war_payload(war, war.clan, war.opponent)
    for side_key, side, opp in (("clan", war.clan, war.opponent), ("opponent", war.opponent, war.clan)):
        by_tag = {m["tag"]: m for m in payload[side_key]["members"]}
        assert len(by_tag) == n
        for member in side.members:
            assert _payload_stats(by_tag[member.tag]) == _reference(member.tag, opp.members)


def test_tie_keeps_first_attack_in_scan_order() -> None:
    # 5v5, every attack 3 stars on the same defender -> the first one in opponent order wins
    war = _war(5, 2, 1.0, 7)
    for opp in war.opponent.members:
        for a in opp.attacks:
            a.stars = 3
            a.defender_tag = "#AAAP0"
    payload = build_war_payload(war, war.clan, war.opponent)
    target = next(m for m in payload["clan"]["members"] if m["tag"] == "#AAAP0")
    first = war.opponent.members[0].attacks[0]
    assert target["bestOpponentAttack"]["attackerTag"] == first.attacker_tag
    assert target["bestOpponentAttack"]["order"] == first.order
    assert target["opponentAttacks"] == 3 * sum(len(o.attacks) for o in war.opponent.members)


def test_member_without_defenses() -> None:
    war = _war(10, 2, 0.0, 9)  # nobody attacked
    payload = build_war_payload(war, war.clan, war.opponent)
    for m in payload["clan"]["members"] + payload["opponent"]["members"]:
        assert m["bestOpponentAttack"] is None
        assert m["opponentAttacks"] == 0
