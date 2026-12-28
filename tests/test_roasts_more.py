"""v1.3.4: roasts 21-35 and gender-neutral roast wording."""
import re

import pytest

from cs2tracker import awards, roasts

NAMES = {1: "Ann", 2: "Bo"}
ALIVE = {"avg_time_alive_s": 80 * 24}


def tot(**raw):
    raw.setdefault("_w", dict(ALIVE))
    return awards.derive({"matches": 1, "rounds_played": 24, **raw})


def cands(p1, p2=None, ticked=2):
    totals = {1: p1}
    if ticked == 2:
        totals[2] = p2 if p2 is not None else tot()
    played = {p: 1 for p in totals}
    return roasts.candidates(totals, played, 1, {})


def by_id(cs, tid):
    return next((c for c in cs if c["id"] == tid), None)


# id: (trigger totals, below-trigger totals, trash, friendly)
NEW = {
    21: (dict(team_kills=1), dict(team_kills=0),
         "Ann killed 1 teammate. Wrong team, right aim.",
         "Ann took out 1 teammate. Keeping everyone on their toes."),
    22: (dict(nades_thrown={"decoy": 3}), dict(nades_thrown={"decoy": 2}),
         "Ann threw 3 decoys. The enemy wasn't fooled. Neither were we.",
         "Ann threw 3 decoys. A true believer in the art of deception."),
    23: (dict(nades_thrown={"molotov": 10}), dict(nades_thrown={"molotov": 9}),
         "Ann threw 10 molotovs. Not a CS player, an arsonist.",
         "Ann threw 10 molotovs. Keeping the whole map warm."),
    24: (dict(nades_thrown={"he": 5, "molotov": 5}, utility_dmg=100),
         dict(nades_thrown={"he": 5, "molotov": 5}, utility_dmg=101),
         "Ann threw 10 HEs and molotovs for 100 damage. Fireworks, basically.",
         "Ann threw 10 HEs and molotovs for 100 damage. Pretty, though."),
    25: (dict(_w={"avg_time_alive_s": 35 * 24}), dict(_w={"avg_time_alive_s": 36 * 24}),
         "Ann lived 35 seconds a round on average. Speedrun any%.",
         "Ann lived 35 seconds a round on average. Always first to the action."),
    26: (dict(weapons_dropped_to_enemies=3), dict(weapons_dropped_to_enemies=2),
         "Ann armed the enemy 3 times. Charity starts at home.",
         "Ann lent the enemy a gun 3 times. Generous to a fault."),
    27: (dict(taser_buys=2, zeus_kills=0), dict(taser_buys=2, zeus_kills=1),
         "Ann bought 2 tasers and zapped nobody.",
         "Ann bought 2 tasers. The big zap is coming, any day now."),
    28: (dict(blind_kills=2), dict(blind_kills=1),
         "Ann got 2 kills while blind. Eyes are overrated.",
         "Ann got 2 kills while blind. Who needs to see, anyway?"),
    29: (dict(noscope_kills=1), dict(noscope_kills=0),
         "Ann hit a no-scope. We'll be hearing about this for a year.",
         "Ann hit a no-scope. Absolute cinema."),
    30: (dict(ninja_defuses=1), dict(ninja_defuses=0),
         "Ann defused right under the enemy's nose. Rude.",
         "Ann pulled off a ninja defuse. Sneaky and stylish."),
    31: (dict(closest={"m": 1.0, "weapon": "ak47", "round": 3}),
         dict(closest={"m": 1.1, "weapon": "ak47", "round": 3}),
         "Ann got a kill from 1.0 m away. That's not a gunfight, that's a hug.",
         "Ann got a kill from 1.0 m away. Up close and personal."),
    32: (dict(deaths=19), dict(deaths=18),
         "Ann died 19 times. The death cam has a favourite.",
         "Ann died 19 times. Spent a lot of time supporting from the sidelines."),
    33: (dict(rounds_survived=8, kills=8), dict(rounds_survived=8, kills=9),
         "Ann survived 8 rounds with 8 kills. Alive, technically.",
         "Ann survived 8 rounds with 8 kills. Safe and sound, every time."),
    34: (dict(flash_assists=5), dict(flash_assists=4),
         "Ann got 5 flash assists. Does the work, someone else gets the kill.",
         "Ann got 5 flash assists. The unsung hero of the night."),
    35: (dict(plants=8), dict(plants=7),
         "Ann planted 8 times. Bomb delivery, no tips.",
         "Ann planted the bomb 8 times. Reliable delivery service."),
}

# person 2 for roast 32 must be ticked with fewer deaths
P2 = {32: dict(deaths=10)}


def test_ids_are_1_to_35():
    assert [t["id"] for t in roasts.TEMPLATES] == list(range(1, 36))


def test_no_gendered_words():
    bad = re.compile(r"(?i)\b(he|his|him|he's|he'd|himself|she|her|hers|herself)\b")
    for t in roasts.TEMPLATES:
        for level in ("trash", "friendly"):
            assert not bad.search(t[level]), (t["id"], level, t[level])


def test_reworded_trash():
    trash = {t["id"]: t["trash"] for t in roasts.TEMPLATES}
    assert trash[1] == ("{name} flashed their own team {n} times. "
                        "At this point the other team is paying them.")
    assert trash[3] == ("{name} died with {n} grenades still in their pocket. "
                        "Saving them for retirement.")
    assert trash[11] == "{name} got {n} wallbang kills. Walls are scared. Enemies aren't."
    assert trash[14] == ("{name} played {p} of {t} matches and still topped the K/D. "
                         "Imagine if they'd stayed.")
    assert trash[19] == "{name} hit {s}% of their shots. Stormtroopers are taking notes."


@pytest.mark.parametrize("tid", sorted(NEW))
def test_new_roast_fires(tid):
    on, _, trash, friendly = NEW[tid]
    c = by_id(cands(tot(**on), tot(**P2.get(tid, {}))), tid)
    assert c is not None and c["person"] == 1
    assert roasts.render(c, NAMES, "trash") == trash
    assert roasts.render(c, NAMES, "friendly") == friendly


@pytest.mark.parametrize("tid", sorted(NEW))
def test_new_roast_silent_below(tid):
    _, off, _, _ = NEW[tid]
    assert by_id(cands(tot(**off), tot(**P2.get(tid, {}))), tid) is None


def test_team_kills_plural():
    c = by_id(cands(tot(team_kills=3)), 21)
    assert roasts.render(c, NAMES, "trash") == "Ann killed 3 teammates. Wrong team, right aim."


def test_closest_none_no_roast():
    assert by_id(cands(tot(closest=None), tot(closest=None)), 31) is None


def test_no_nades_no_roast_24():
    t = tot(utility_dmg=0)
    assert t["util_dmg_per_nade"] is None
    assert by_id(cands(t), 24) is None


def test_deaths_top_needs_two_people():
    assert by_id(cands(tot(deaths=40), ticked=1), 32) is None


def test_no_time_alive_data_no_roast_25():
    # older event files without avg_time_alive_s derive 0.0: not "lived 0 seconds"
    assert by_id(cands(tot(_w={}), tot(_w={})), 25) is None


def test_sparse_totals_no_crash():
    sparse = {1: awards.derive({"matches": 1, "rounds_played": 24}),
              2: awards.derive({"matches": 1, "rounds_played": 24})}
    assert isinstance(roasts.candidates(sparse, {1: 1, 2: 1}, 1, {}), list)


def test_zero_distance_closest_is_not_a_roast():
    # missing positions can record a 0.0 m kill; that's bad data, not a hug
    t = tot(closest={"m": 0.0, "weapon": "ak47", "round": 3})
    assert t["closest_m"] is None
    assert by_id(cands(t), 31) is None
