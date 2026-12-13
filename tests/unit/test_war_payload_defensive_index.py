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


def _war_with_best(n: int, apm: int, fill: float, seed: int, drop_best: float) -> Any:
    """Like _war(), with the API's bestOpponentAttack filled in, few distinct destruction values
    (so keys tie) and some members' bestOpponentAttack left out or naming a non-attacker."""
    rng = random.Random(seed)
    clan = _side("#AAA", "#BBB", n, apm, fill, rng)
    opp = _side("#BBB", "#AAA", n, apm, fill, rng)
    for side in (clan, opp):
        for m in side["members"]:
            for a in m.get("attacks", []):
                a["destructionPercentage"] = rng.choice([0, 50, 100])
    for side, other in ((clan, opp), (opp, clan)):
        defs: Dict[str, List[Dict[str, Any]]] = {}
        for m in other["members"]:
            for a in m.get("attacks", []):
                defs.setdefault(a["defenderTag"], []).append(a)
        for m in side["members"]:
            d = defs.get(m["tag"])
            roll = rng.random()
            if not d or roll < drop_best / 2:
                continue
            if roll < drop_best:
                m["bestOpponentAttack"] = {"attackerTag": "#NOBODY", "defenderTag": m["tag"]}
            else:
                m["bestOpponentAttack"] = max(d, key=lambda a: (a["stars"], a["destructionPercentage"]))
    raw = {"state": "inWar", "teamSize": n, "attacksPerMember": apm,
           "preparationStartTime": "20261212T100000.000Z", "startTime": "20261213T100000.000Z",
           "endTime": "20261214T100000.000Z", "clan": clan, "opponent": opp}
    war = wars.ClanWar(data=raw, client=None, clan_tag="#AAA")
    prime_war_lazy_properties(war)
    return war


def _coc_previous_best(member: Any) -> Optional[Tuple[str, str, int]]:
    try:
        a = getattr(member, "previous_best_opponent_attack", None)
    except ValueError:
        a = None
    return (a.attacker_tag, a.defender_tag, a.order) if a else None


@pytest.mark.parametrize("n,apm,fill,seed,drop_best", [
    (50, 2, 0.9, 11, 0.0), (30, 2, 1.0, 12, 0.3), (15, 1, 0.9, 13, 0.2), (5, 2, 1.0, 14, 0.5),
    (5, 3, 1.0, 15, 0.0), (10, 2, 0.0, 16, 0.0),
])
def test_previous_best_matches_coc_property(n: int, apm: int, fill: float, seed: int,
                                            drop_best: float) -> None:
    """The payload's previousBestOpponentAttack equals coc.py's own property (tracker #0164),
    including key ties, double attacks on one base and a missing or unknown best attacker."""
    war = _war_with_best(n, apm, fill, seed, drop_best)
    payload = build_war_payload(war, war.clan, war.opponent)
    for side_key, side in (("clan", war.clan), ("opponent", war.opponent)):
        by_tag = {m["tag"]: m for m in payload[side_key]["members"]}
        for member in side.members:
            got = by_tag[member.tag]["previousBestOpponentAttack"]
            got_key = (got["attackerTag"], got["defenderTag"], got["order"]) if got else None
            assert got_key == _coc_previous_best(member), member.tag


def test_type_read_once_keeps_payload_fields() -> None:
    """`type` and `is_cwl` keep coc.py's values for a regular war and a CWL war."""
    war = _war(5, 2, 1.0, 21)
    payload = build_war_payload(war, war.clan, war.opponent)
    assert payload["type"] == str(war.type) and payload["is_cwl"] is war.is_cwl is False
    war.war_tag = "#8QWERTY"
    payload = build_war_payload(war, war.clan, war.opponent)
    assert payload["type"] == "cwl" and payload["is_cwl"] is True
