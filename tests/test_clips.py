"""v1.3.5: clip scoring, clip files, notifications and kept demos."""
import base64
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.dom import minidom

import pytest

from cs2tracker import clips, db, notify, retention, steam_sync
from cs2tracker.clips import Play, score
from cs2tracker.events import EVENTS_FORMAT, KILL_COLS, EventBundle
from cs2tracker.importer import store_bundle

ME, PAL = "11111111111111111", "11111111111111112"
MINE = [ME, PAL, "11111111111111113", "11111111111111114", "11111111111111115"]
ENEMY = [f"2222222222222222{i}" for i in range(5)]
S = 64
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def play(secs, flags=None, **kw):
    return Play([int(s * S) for s in secs], flags or [set() for _ in secs], **kw)


# ------------------------------------------------------------------ scoring

def test_ancient_4k_with_a_long_gap():
    p = play([0, 6, 42.5, 46.6], [set(), {"headshot"}, set(), set()], clutch=2, health=55,
             ended_round=True)
    s = score(p)
    assert (s.play, s.watch, s.final) == (65 + 10 + 3 + 5, 50 - 10 + 10, 67)   # 66.5 rounds up
    p.clutch = 0
    assert score(p).final == 62        # clip-worthy without the clutch as well


def test_nuke_zeus_3k():
    s = score(play([0, 1.7, 2.5], [{"zeus"}, {"headshot", "smoke"}, {"headshot", "smoke"}]))
    assert (s.play, s.watch, s.final) == (40 + 6 + 12, 50 + 30 + 10, 74)
    s = score(play([0, 1.7, 2.5], [{"zeus"}, {"headshot"}, {"headshot"}]))
    assert s.final == 68


@pytest.mark.parametrize("secs,watch", [
    ([0, 2, 5], 80), ([0, 2, 5.1], 65), ([0, 5, 10], 65), ([0, 5, 10.1], 50),
    ([0, 8, 16], 50), ([0, 8.1, 9], 55), ([0, 9, 18], 30), ([0, 9, 18, 27, 36], 10)])
def test_speed_and_long_gaps(secs, watch):
    assert score(play(secs)).watch == watch


@pytest.mark.parametrize("n,points,watch", [(2, 10, 0), (3, 20, 15), (4, 30, 15), (5, 40, 15)])
def test_clutch_points(n, points, watch):
    base, s = score(play([0, 20])), score(play([0, 20], clutch=n))
    assert (s.play - base.play, s.watch - base.watch) == (points, watch)


def test_low_health_and_special_kills():
    base = score(play([0, 20]))
    for hp, low in ((20, True), (21, False), (1, True), (0, False)):
        s = score(play([0, 20], health=hp))
        assert (s.play - base.play, s.watch - base.watch) == ((8, 10) if low else (0, 0))
    # two special flags on one kill count once; a noscope also has style
    s = score(play([0, 20], [{"noscope", "smoke"}, {"in_air"}]))
    assert (s.play - base.play, s.watch - base.watch) == (12, 10)


def test_bonuses_count_once_each():
    base = score(play([0, 20]))
    for f in ("opening", "trade", "eco"):
        for flags in ([{f}, set()], [{f}, {f}]):
            s = score(play([0, 20], flags))
            assert (s.play - base.play, s.watch - base.watch) == (5, 0)
    s = score(play([0, 20], defused=True))
    assert (s.play - base.play, s.watch - base.watch) == (5, 0)


@pytest.mark.parametrize("n,name", [(100, "Banger"), (80, "Banger"), (79, "Strong"), (60, "Strong"),
                                    (59, "Solid"), (40, "Solid"), (39, "Standard"), (0, "Standard")])
def test_tiers(n, name):
    assert clips.tier(n) == name


def test_scores_stay_within_0_and_100():
    top = score(play([0, 1, 2, 3, 4], [{"headshot", "noscope"}] * 5, clutch=5, health=1,
                     ended_round=True))
    assert (top.play, top.watch, top.final) == (100, 100, 100)
    slow = score(Play([i * 9 * S for i in range(8)], [set()] * 8))
    assert slow.watch == 0


def test_reasons_add_up():
    s = score(play([0, 9, 10], [{"headshot"}, {"knife"}, set()], clutch=3, health=5))
    for which, total in (("play", s.play), ("watch", s.watch)):
        assert sum(r["points"] for r in s.reasons if r["score"] == which) == total


def test_candidates():
    ok = clips.is_candidate
    assert ok(play([0, 1, 2])) and ok(play([0], clutch=2))
    assert not ok(play([0, 1])) and not ok(play([0, 1], [{"headshot"}, {"blind", "in_air"}]))
    assert not ok(play([0], [{"knife"}])) and not ok(play([], clutch=3))
    for f in ("noscope", "wallbang", "smoke", "knife", "zeus"):
        assert ok(play([0, 1], [{f}, set()]))


# ------------------------------------------------------------------ plays from an event file

def cols(rows, names):
    return {c: [r.get(c) for r in rows] for c in names}


def bundle(kills, rounds=1, winner="CT", reason="t_killed", damage=(), end_s=100):
    """Rounds of 200 s: start 0, live from 10 s, end at end_s. My team is CT.
    kills: (round, second, attacker, victim, {column: value})."""
    base = lambda r: 1000 + (r - 1) * 200 * S  # noqa: E731
    at = lambda r, s: base(r) + int(s * S)  # noqa: E731
    team = {**{x: 3 for x in MINE}, **{x: 2 for x in ENEMY}}
    ends = [at(r, end_s) for r in range(1, rounds + 1)]
    ks = [{**dict.fromkeys(KILL_COLS), "tick": at(r, s), "round": r, "attacker_steamid": a,
           "user_steamid": v, "attacker_team_num": team.get(a), "user_team_num": team[v],
           "weapon": "ak47", "headshot": False, "penetrated": 0,
           "team_kill": a is not None and a != v and team[a] == team[v], **x}
          for r, s, a, v, x in kills]
    ds = [{"tick": at(r, s), "user_steamid": v, "attacker_steamid": ENEMY[0], "weapon": "ak47",
           "health": hp, "dmg_health": 1, "attacker_team_num": 2, "user_team_num": team[v]}
          for r, s, v, hp in damage]
    te = [{"tick": t, "steamid": x, "team_num": team[x], "name": f"p{x[-2:]}", "kills_total": 0,
           "deaths_total": 0, "assists_total": 0} for t in ends for x in team]
    tables = {
        "rounds": {"round": list(range(1, rounds + 1)), "tick": ends, "winner": [winner] * rounds,
                   "reason": [reason] * rounds,
                   "start_tick": [base(r) for r in range(1, rounds + 1)],
                   "freeze_end_tick": [at(r, 10) for r in range(1, rounds + 1)]},
        "ticks_end": cols(te, te[0]), "kills": cols(ks, KILL_COLS),
        "damage": cols(ds, ["tick", "user_steamid", "attacker_steamid", "weapon", "health",
                            "dmg_health", "attacker_team_num", "user_team_num"])}
    return EventBundle({"format": EVENTS_FORMAT, "map": "de_nuke", "server": "", "tick_rate": S,
                        "last_tick": ends[-1], "valve_match_id": None,
                        "players": [{"steam_id": x, "name": f"p{x[-2:]}"} for x in team]}, tables)


K3 = [(1, 20 + i, ME, ENEMY[i], {"headshot": True}) for i in range(3)]


def mine(b):
    return clips.find_plays(b, [ME])[ME]


def test_play_details():
    (c,) = mine(bundle(K3, damage=[(1, 15, ME, 40), (1, 21, ME, 12), (1, 60, ME, 3)]))
    assert (c["round"], c["title"], c["label"], c["clutch_size"]) == (1, "3K on Nuke", "3K", None)
    assert c["health_at_last_kill"] == 12 and not c["ended_round"]
    assert c["kills"][0] == {"tick": 1000 + 20 * S, "weapon": "ak47", "flags": ["headshot", "opening"],
                             "victim": {"steam_id": ENEMY[0], "name": "p20"}}


def test_team_kills_and_warmup_ignored():
    assert mine(bundle(K3[:2] + [(1, 25, ME, PAL, {})])) == []
    assert mine(bundle(K3[:2] + [(1, -5, ME, ENEMY[4], {})])) == []


def test_one_candidate_per_round_and_health_resets():
    b = bundle(K3 + [(2, *k[1:]) for k in K3], rounds=2, damage=[(1, 15, ME, 9)])
    assert [(c["round"], c["health_at_last_kill"]) for c in mine(b)] == [(1, 9), (2, 100)]


def test_flags_from_the_event_file():
    b = bundle([(1, 20, ME, ENEMY[0], {"weapon": "taser"}),
                (1, 21, ME, ENEMY[1], {"weapon": "knife_t", "attackerinair": True}),
                (1, 22, ME, ENEMY[2], {"weapon": "awp", "noscope": True, "penetrated": 1,
                                       "thrusmoke": True, "attackerblind": True})])
    assert [k["flags"] for k in mine(b)[0]["kills"]] == [
        ["opening", "zeus"], ["in_air", "knife"], ["blind", "noscope", "smoke", "wallbang"]]


def flags_of(b):
    return [k["flags"] for k in mine(b)[0]["kills"]]


def test_opening_kill_is_the_rounds_first():
    assert flags_of(bundle([(1, 15, PAL, ENEMY[4], {})] + K3))[0] == ["headshot"]


def test_trade_within_two_seconds_of_a_teammates_death():
    die = lambda s: [(1, s, ENEMY[0], PAL, {})]  # noqa: E731
    assert "trade" in flags_of(bundle(die(18) + K3))[0]
    assert "trade" not in flags_of(bundle(die(17.9) + K3))[0]
    assert "trade" not in flags_of(bundle([(1, 19, ENEMY[4], PAL, {})] + K3))[0]   # another killer


def test_eco_kill_needs_a_pistol_and_a_rifle_in_hand():
    def go(weapon, held, at=19.5):
        b = bundle([(1, 20 + i, ME, ENEMY[i], {"weapon": weapon}) for i in range(3)])
        b.tables["positions"] = {"tick": [1000 + int(at * S)], "steamid": [ENEMY[0]],
                                 "active_weapon_name": [held]}
        return "eco" in flags_of(b)[0]
    assert go("deagle", "AK-47") and go("usp_silencer", "AWP")
    assert not go("ak47", "AK-47") and not go("deagle", "MP9") and not go("deagle", "AK-47", 15)
    assert "eco" not in flags_of(bundle(K3))[0]          # no positions in the event file


def test_defuse_counts_only_with_an_enemy_alive():
    def go(kills, who=ME, event="bomb_defused"):
        b = bundle(kills)
        b.tables["bomb"] = {"event": [event], "tick": [1000 + 50 * S], "user_steamid": [who]}
        return mine(b)[0]["defused_under_pressure"]
    assert go(K3) and not go(K3, PAL) and not go(K3, event="bomb_planted")
    assert not go(K3 + [(1, 30 + i, PAL, ENEMY[3 + i], {}) for i in range(2)])


def mates_die(n=4):
    return [(1, 12 + i, ENEMY[4], MINE[1 + i], {}) for i in range(n)]


def test_won_and_lost_clutch():
    kills = mates_die() + [(1, 30, ME, ENEMY[0], {})]
    (c,) = mine(bundle(kills))                     # 1v5, won with a single kill
    assert (c["clutch_size"], c["label"]) == (5, "1v5 clutch")
    assert mine(bundle(kills, winner="T")) == []
    assert mine(bundle(mates_die())) == []         # won without a kill of mine: no play


def test_1v1_is_no_clutch():
    kills = [(1, 11 + i, ME, ENEMY[i], {}) for i in range(1)] + \
            [(1, 13 + i, PAL, ENEMY[1 + i], {}) for i in range(3)] + \
            [(1, 20 + i, ENEMY[4], MINE[1 + i], {}) for i in range(4)] + [(1, 30, ME, ENEMY[4], {})]
    assert mine(bundle(kills)) == []


def test_last_kill_ended_the_round():
    kills = K3 + [(1, 24, PAL, ENEMY[3], {})]
    end = [(1, 100, ME, ENEMY[4], {})]
    assert mine(bundle(kills + end))[0]["ended_round"]
    assert not mine(bundle(kills + end, reason="bomb_defused"))[0]["ended_round"]
    assert not mine(bundle(kills + [(1, 100, PAL, ENEMY[4], {})]))[0]["ended_round"]


# ------------------------------------------------------------------ files, notifications, demos

@pytest.fixture
def world(tmp_path, make_db):
    conn = make_db()
    db.set_setting(conn, "me_steam_id", ME)
    db.set_setting(conn, clips.SINCE_KEY, db._utc_iso(NOW - timedelta(days=1)))
    events = tmp_path / "events"

    def add(kills=K3, started=NOW, valve=77, friend=True, **kw):
        b = bundle(kills, **kw)
        demo = tmp_path / "replays" / f"{valve}.dem"
        demo.parent.mkdir(exist_ok=True)
        demo.write_bytes(b"demo")
        mid = db.insert_match(conn, db.NewMatch(
            source="demo", valve_match_id=valve, demo_sha256=f"sha{valve}", demo_path=str(demo),
            map="de_nuke", started_at=started, my_team_score=13, enemy_score=2))
        for sid in MINE + ENEMY:
            conn.execute("INSERT OR IGNORE INTO account(steam_id) VALUES (?)", (sid,))
            conn.execute("INSERT INTO match_player(match_id, steam_id, team) VALUES (?,?,?)",
                         (mid, sid, "mine" if sid in MINE else "enemy"))
        if friend:
            row = conn.execute("SELECT id FROM person WHERE display_name='Pal'").fetchone()
            pid = row[0] if row else db.create_person(conn, "Pal", False)
            conn.execute("UPDATE account SET person_id=? WHERE steam_id=?", (pid, PAL))
        for t in b.tables["rounds"]["tick"]:
            conn.execute("INSERT INTO round(match_id, number, end_tick) VALUES (?,1,?)", (mid, t))
        store_bundle(conn, mid, b, events)
        conn.commit()
        clips.score_safely(conn, mid, ME, events, b)
        return mid
    sent = []
    add.conn, add.events, add.sent = conn, events, sent
    add.announce = lambda mid: clips.announce(conn, mid, ME, events,
                                              lambda text, m: sent.append((text, m)))
    yield add
    conn.close()


PAL3 = [(1, 40 + i, PAL, ENEMY[i + 2], {"weapon": "taser", "headshot": True}) for i in range(3)]


def test_clip_file(world):
    mid = world(kills=K3[:2] + [(1, 22, ME, ENEMY[4], {})])
    p = clips.clip_path(world.events, mid)
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1 and data["match_id"] == mid and data["tickrate"] == 64
    assert data["owner_steam_id"] == ME and data["valve_match_id"] == "77"
    assert data["map"] == "de_nuke" and data["demo_path"].endswith("77.dem")
    assert len(data["candidates"]) == 1 and data["friend_candidates"] == []
    assert not list(p.parent.glob("*.tmp"))


def test_friend_plays_are_kept_apart(world):
    mid = world(kills=PAL3)
    data = clips.read_file(world.events, mid, ME)
    assert data["candidates"] == []
    (c,) = data["friend_candidates"]
    assert (c["steam_id"], c["player_name"]) == (PAL, "Pal")
    assert world.announce(mid)
    assert world.sent[0][0].startswith("Clip-worthy: Pal 3K on Nuke, round 1, score ")


def test_strangers_are_not_scored(world):
    mid = world(kills=PAL3, friend=False)
    assert clips.read_file(world.events, mid, ME)["friend_candidates"] == []


def test_message_text():
    c = {"title": "3K on Nuke", "round": 8, "score": 68}
    data = {"candidates": [c, {**c, "score": 61}, {**c, "score": 59}],
            "friend_candidates": [{**c, "score": 68, "player_name": "Pal"}]}
    assert clips.message(data, 60, False) == \
        "Clip-worthy: 3K on Nuke, round 8, score 68 (+1 more)"
    assert clips.message(data, 60, True).endswith("Nuke, round 8, score 68 (+2 more)")
    assert clips.message(data, 69, True) is None


def test_never_announced_twice(world):
    mid = world()
    assert world.announce(mid) and not world.announce(mid)
    db.delete_match(world.conn, mid, world.events)
    again = world()                                  # deleted and downloaded again
    assert not world.announce(again) and len(world.sent) == 1


def test_old_matches_and_switches(world):
    old = world(started=NOW - timedelta(days=2), valve=1)
    assert not world.announce(old)
    pal = world(kills=PAL3, valve=2)
    db.set_setting(world.conn, clips.FRIENDS_KEY, "0")
    assert not world.announce(pal)
    new = world(valve=3)
    db.set_setting(world.conn, clips.THRESHOLD_KEY, "99")
    assert not world.announce(new)
    db.set_setting(world.conn, clips.THRESHOLD_KEY, "60")
    db.set_setting(world.conn, clips.NOTIFY_KEY, "0")
    assert not world.announce(new) and world.sent == []


def test_rescore_is_silent_and_repairs(world, monkeypatch):
    monkeypatch.setattr(notify, "_background", lambda s: pytest.fail("notified"))
    mid = world()
    clips.clip_path(world.events, mid).write_text("{half")
    assert clips.rescore_all(world.conn, ME, world.events) == {"scored": 1, "failed": []}
    assert clips.top(world.conn, ME, world.events)[0]["match_id"] == mid
    assert world.sent == []


def test_new_scoring_numbers_make_files_stale(world, monkeypatch):
    mid = world()
    monkeypatch.setattr(clips, "RULES", "other")
    assert clips.read_file(world.events, mid, ME) is None
    assert clips.get(world.conn, mid, ME, world.events)["scoring_rules"] == "other"


def test_scoring_failure_is_logged_not_raised(world, monkeypatch, caplog):
    mid = world()

    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(clips, "find_plays", boom)
    clips.score_safely(world.conn, mid, ME, world.events)
    assert "couldn't score" in caplog.text and not clips.clip_path(world.events, mid).exists()
    assert not world.announce(mid)


def test_retention_keeps_clip_worthy_demos(world):
    old = NOW - timedelta(days=30)
    ids = {"mine": world(started=old, valve=1), "pal": world(kills=PAL3, started=old, valve=2),
           "dull": world(kills=K3[:1], started=old, valve=3)}
    for k in (clips.NOTIFY_KEY, clips.FRIENDS_KEY):      # switches don't matter here
        db.set_setting(world.conn, k, "0")
    clips.clip_path(world.events, ids["pal"]).unlink()   # not scored yet: scored first
    root = Path(clips.read_file(world.events, ids["mine"], ME)["demo_path"]).parent
    view = lambda k: clips.match_view(world.conn, ids[k], ME, world.events, 7)  # noqa: E731
    assert (view("mine")["demo"], view("dull")["demo"]) == ("kept", "deletes")
    assert view("dull")["delete_on"] == db._utc_iso(old + timedelta(days=7))
    clean = lambda: retention.delete_old_demos(world.conn, 7, world.events, [root])[0]  # noqa: E731
    assert clean() == 1
    assert sorted(p.name for p in root.iterdir()) == ["1.dem", "2.dem"]
    assert clips.read_file(world.events, ids["dull"], ME)["demo_path"] is None
    assert clips.kept_summary(world.conn, world.events) == {"kept_demos": 2, "kept_demo_bytes": 8}
    db.set_setting(world.conn, clips.THRESHOLD_KEY, "100")   # nothing is clip-worthy now
    assert clean() == 2


def test_retention_keeps_the_demo_when_scoring_fails(world, monkeypatch):
    mid = world(kills=K3[:1], started=NOW - timedelta(days=30))
    clips.remove(world.events, mid)
    monkeypatch.setattr(clips, "find_plays", lambda *a: 1 / 0)
    assert clips.keeps_demo(world.conn, mid, world.events)


def test_update_announces_only_new_demos(tmp_path, make_db, monkeypatch):
    from cs2tracker.importer import ImportResult
    conn, seen = make_db(), []
    (tmp_path / "r").mkdir()
    files = [tmp_path / "r" / n for n in ("a.dem", "b.dem", "c.dem")]
    res = [ImportResult("a", "added", 1, ""), ImportResult("b", "attached", 2, ""),
           ImportResult("c", "skipped", 3, "")]
    monkeypatch.setattr(steam_sync.importer, "scan_folder", lambda *a: files)

    def batch(conn, paths, me, backups, on_progress=None, **kw):
        for i, r in enumerate(res, 1):
            on_progress(i, 3, r)
        return res
    monkeypatch.setattr(steam_sync.importer, "import_batch", batch)
    steam_sync.update(conn, {"me_steam_id": ME, "replays_dir": str(tmp_path / "r"),
                             "backups_dir": str(tmp_path / "b")}, on_match=seen.append)
    assert seen == [1, 2]


def test_notification_script_is_safe():
    evil = "Clip-worthy: '); Remove-Item x; <b>&\" 3K"
    s = notify.show_script(evil, "http://127.0.0.1:5000/#matches/7", "7")
    assert "Remove-Item" not in s
    xml = base64.b64decode(re.search(r"FromBase64String\('([^']+)'\)", s).group(1)).decode()
    assert "&lt;b&gt;&amp;" in xml and 'launch="http://127.0.0.1:5000/#matches/7"' in xml
    minidom.parseString(xml)


def test_notification_failure_is_quiet():
    def broken(*a, **k):
        raise FileNotFoundError("powershell.exe")
    assert notify._run("x", run=broken) is False


def test_settings_api(make_app):
    c = make_app()
    s = c.get("/api/settings").json()
    assert (s["clip_threshold"], s["clip_notify"], s["clip_notify_friends"]) == (60, True, True)
    assert c.put("/api/settings", json={"clip_threshold": 101}).status_code == 400
    s = c.put("/api/settings", json={"clip_threshold": 75, "clip_notify": False}).json()
    assert (s["clip_threshold"], s["clip_notify"], s["clip_notify_friends"]) == (75, False, True)
    assert c.app.state.ctx.db_path.parent.joinpath("logs").is_dir()


def test_since_is_set_once(make_app):
    ctx = make_app().app.state.ctx
    with ctx.db() as conn:
        first = db.get_setting(conn, clips.SINCE_KEY)
        assert first
        clips.start_announcing(conn)
        assert db.get_setting(conn, clips.SINCE_KEY) == first


def test_match_clips_route(world, make_app):
    mid = world()
    c = make_app()
    d = c.get(f"/api/matches/{mid}/clips").json()
    assert d["plays"][0]["flagged"] and d["plays"][0]["mine"] and d["demo"] == "on_disk"
    assert c.get("/api/matches/999/clips").status_code == 404
