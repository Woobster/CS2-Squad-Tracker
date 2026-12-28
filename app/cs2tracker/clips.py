"""Clip scoring: find each match's best plays, score them, and write them to a file.

``clips/<match id>.json`` in the data folder is the only store (no database table): the
Matches page, demo retention and a separate clip-maker program all read it. The format is
documented in ``docs/clips-format.md``. A file that is missing, from another owner or made
with other scoring numbers is simply made again from the match's event file.

A play is one player's round with 3+ kills, a won clutch (1v2 or higher) with at least one
kill, or 2 kills of which one is a noscope, wallbang, smoke, knife or Zeus kill. The owner's
plays are ``candidates``; those of people on the People tab who were on the owner's team are
``friend_candidates``. Only matches that count in the stats (db.counted) are scored.

Kills are the app's "real", "live" kills (funstats.kill_frame) plus those after the round
end, which belong to the round that just ended. Team kills and warmup never count.

Nothing here may break an import: importers call ``score_safely`` / ``announce``, which log
and carry on.
"""
import hashlib
import json
import logging
import logging.handlers
import math
import os
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cs2tracker import db, funstats
from cs2tracker.demo import is_knife, stats_from_bundle
from cs2tracker.events import EventBundle, read_bundle

log = logging.getLogger(__name__)

# ------------------------------------------------------------------ the numbers to tune
# Changing any of these makes every saved clip file stale: it is scored again when needed.
SCORING = {
    "play": {
        "kills": {2: 15, 3: 40, 4: 65, 5: 90},      # 5 = five or more; 1 kill = 0
        "clutch": {2: 10, 3: 20, 4: 30, 5: 40},     # won 1vN
        "headshot": 3,                              # per headshot kill
        "special": 6,                               # per kill with any of SPECIAL_FLAGS
        "low_health": 8,
        "ended_round": 5,
        # once per play each:
        "opening": 5,                               # the round's first kill
        "trade": 5,                                 # killed a teammate's killer within trade_s
        "trade_s": 2,
        "eco": 5,                                   # pistol kill on someone holding a rifle
        "defuse": 5,                                # defused with an enemy still alive
    },
    "watch": {
        "start": 50,
        "fast": [[5, 30], [10, 15]],                # first to last kill within s: points
        "long_gap": -10,                            # per gap over long_gap_s
        "long_gap_s": 8,
        "big_clutch": 15,
        "big_clutch_min": 3,                        # won 1v3 or higher
        "ended_round": 10,
        "low_health": 10,
        "style": 10,                                # any STYLE_FLAGS kill
    },
    "low_health_max": 20,
    "tiers": [[80, "Banger"], [60, "Strong"], [40, "Solid"], [0, "Standard"]],
}
THRESHOLD_DEFAULT = 60

SPECIAL_FLAGS = frozenset({"noscope", "wallbang", "smoke", "blind", "in_air"})
STYLE_FLAGS = frozenset({"knife", "zeus", "noscope"})
TWO_KILL_FLAGS = frozenset({"noscope", "wallbang", "smoke", "knife", "zeus"})
FLAG_COLS = (("headshot", "headshot"), ("noscope", "noscope"), ("wallbang", "penetrated"),
             ("smoke", "thrusmoke"), ("blind", "attackerblind"), ("in_air", "attackerinair"))
RIFLES = frozenset({"AK-47", "M4A4", "M4A1-S", "AUG", "SG 553", "AWP", "SCAR-20", "G3SG1"})
HELD_MAX_S = 1.5       # what a victim held is sampled once a second; older than this: unknown
END_REASONS = frozenset({"t_killed", "ct_killed"})   # the round ended with a wiped-out team
END_TICKS = 2                                        # last kill to round end, at most

SCHEMA_VERSION = 1
RULES_VERSION = 1      # raise when the code (not SCORING) changes what a play scores
RULES = hashlib.sha256(json.dumps([RULES_VERSION, SCORING], sort_keys=True).encode()).hexdigest()[:12]

THRESHOLD_KEY = "clip_threshold"
NOTIFY_KEY = "clip_notify"
FRIENDS_KEY = "clip_notify_friends"
SINCE_KEY = "clip_notify_since"       # only matches played after this are announced
ANNOUNCED_KEY = "clip_announced"      # JSON list of match keys already announced


# ------------------------------------------------------------------ scoring

@dataclass
class Play:
    """What the scores depend on. Ticks ascending; one flag set per kill."""
    ticks: list[int]
    flags: list[set[str]]
    clutch: int = 0             # N of a won 1vN (N >= 2), else 0
    health: int | None = 100    # at the last kill; 0 = already dead
    ended_round: bool = False
    defused: bool = False       # defused the bomb with an enemy alive
    tick_rate: int = 64


@dataclass
class Score:
    final: int
    play: int
    watch: int
    reasons: list[dict] = field(default_factory=list)


def _clamp(v: int) -> int:
    return max(0, min(100, v))


def _s(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def score(p: Play) -> Score:
    pl, wa = SCORING["play"], SCORING["watch"]
    n, tr = len(p.ticks), p.tick_rate
    low = p.health is not None and 0 < p.health <= SCORING["low_health_max"]
    reasons: list[dict] = []
    totals = {"play": 0, "watch": 0}

    def give(which: str, points: int, text: str) -> None:
        if points:
            totals[which] += points
            reasons.append({"score": which, "points": points, "text": text})

    give("play", pl["kills"].get(min(n, 5), 0), _s(n, "kill"))
    give("play", pl["clutch"].get(min(p.clutch, 5), 0), f"won a 1v{p.clutch}")
    hs = sum("headshot" in f for f in p.flags)
    give("play", hs * pl["headshot"], _s(hs, "headshot"))
    special = [f & SPECIAL_FLAGS for f in p.flags if f & SPECIAL_FLAGS]
    names = ", ".join(sorted({x.replace("_", "-") for f in special for x in f}))
    give("play", len(special) * pl["special"], f"{_s(len(special), 'special kill')} ({names})")
    low_text = f"{p.health} health at the last kill"
    give("play", pl["low_health"] * low, low_text)
    give("play", pl["ended_round"] * p.ended_round, "last kill ended the round")
    for flag, text in (("opening", "opening kill"), ("eco", "pistol against a rifle"),
                       ("trade", f"traded a teammate within {pl['trade_s']} seconds")):
        give("play", pl[flag] * any(flag in f for f in p.flags), text)
    give("play", pl["defuse"] * p.defused, "defused with an enemy alive")

    give("watch", wa["start"], "starting score")
    if n >= 2:
        span = (p.ticks[-1] - p.ticks[0]) / tr
        for limit, points in wa["fast"]:
            if span <= limit:
                give("watch", points, f"all kills within {limit} seconds")
                break
    gaps = sum((b - a) / tr > wa["long_gap_s"] for a, b in zip(p.ticks, p.ticks[1:]))
    give("watch", gaps * wa["long_gap"], f"{_s(gaps, 'gap')} over {wa['long_gap_s']} seconds")
    give("watch", wa["big_clutch"] * (p.clutch >= wa["big_clutch_min"]), f"won a 1v{p.clutch}")
    give("watch", wa["ended_round"] * p.ended_round, "last kill ended the round")
    give("watch", wa["low_health"] * low, low_text)
    style = sorted({x for f in p.flags for x in f & STYLE_FLAGS})
    give("watch", wa["style"] * bool(style), f"{' and '.join(style)} kill")

    play, watch = _clamp(totals["play"]), _clamp(totals["watch"])
    return Score(math.floor((play + watch) / 2 + 0.5), play, watch, reasons)


def is_candidate(p: Play) -> bool:
    n = len(p.ticks)
    return n >= 3 or (n >= 1 and p.clutch >= 2) or (
        n == 2 and any(f & TWO_KILL_FLAGS for f in p.flags))


def tier(final: int) -> str:
    return next(name for low, name in SCORING["tiers"] if final >= low)


def map_name(m: str | None) -> str:
    s = (m or "?").split("_", 1)[-1] if (m or "").startswith(("de_", "cs_", "ar_")) else m or "?"
    return s[:1].upper() + s[1:]


def label(kills: int, clutch: int) -> str:
    """'3K', 'Ace', '4K 1v2 clutch', '1v3 clutch'."""
    k = "Ace" if kills >= 5 else f"{kills}K" if kills >= 2 else ""
    return " ".join(x for x in (k, f"1v{clutch} clutch" if clutch else "") if x)


# ------------------------------------------------------------------ plays from an event file

def _held(tables: dict, victims: set[str]) -> dict[str, list[tuple[int, str]]]:
    """{steam_id: [(tick, weapon in hand)]} from the once-a-second positions."""
    t = tables.get("positions") or {}
    out: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for tick, sid, w in zip(*(t.get(c, []) for c in ("tick", "steamid", "active_weapon_name"))):
        if sid in victims and w:
            out[sid].append((int(tick), str(w)))
    return out


def _defuses(bundle: EventBundle, mt, reals: list[dict]) -> set[tuple[str, int]]:
    """(player, round) of every defuse made while an enemy was alive."""
    out = set()
    B = funstats._frame(bundle.tables, "bomb", mt.last_tick)
    for event, tick, sid in zip(B["event"], B["tick"], B["user_steamid"]):
        if event != "bomb_defused" or sid is None:
            continue
        r = mt.rnd(tick)
        side = mt.side_of(sid, r)
        if side in (2, 3):
            enemies = {s for s in mt.side if mt.side_of(s, r) == 5 - side}
            if enemies - {k["vic"] for k in reals if k["r"] == r and k["tick"] <= tick}:
                out.add((sid, r))
    return out


def _health_at(damage, mt, sid: str, r: int, tick: int) -> int:
    """Health after the last hit up to tick (kills don't store it): 100 without a hit."""
    hp = 100
    for v, t, h in damage:
        if v == sid and t <= tick and mt.rnd(t) == r:
            hp = h
    return hp


def find_plays(bundle: EventBundle, steam_ids: list[str]) -> dict[str, list[dict]]:
    """{steam_id: candidates}, best first, for the given players."""
    mt = funstats._Match(bundle, stats_from_bundle(bundle))
    K = funstats.kill_frame(bundle, mt)
    names = {p["steam_id"]: p["name"] for p in bundle.header.get("players", [])}
    reasons = [str(r) for _, r in sorted(zip(bundle.tables["rounds"]["tick"],
                                             bundle.tables["rounds"]["reason"]))]
    wanted = set(steam_ids)
    clutches = {(la.round, la.steam_id): min(la.enemies, 5)
                for la in funstats.last_alives(mt, K[K["live"].astype(bool)])
                if la.won and la.enemies >= 2 and la.steam_id in wanted}
    D = funstats._frame(bundle.tables, "damage", mt.last_tick)
    damage = [(v, int(t), max(int(funstats._num(h, 0)), 0)) for t, _, v, h in sorted(
        ((t, -funstats._num(h, 0), v, h) for t, v, h in
         zip(D["tick"], D["user_steamid"], D["health"]) if v in wanted), key=lambda x: x[:2])]

    by: dict[tuple[str, int], list[dict]] = defaultdict(list)
    reals: list[dict] = []
    opened: set[int] = set()
    trade_ticks = SCORING["play"]["trade_s"] * mt.tr
    last_real: dict[tuple[int, int], int] = {}     # (round, victims' team) -> last tick
    for k in K.to_dict("records"):
        if not k["real"] or k["tick"] < mt.fe[k["r"] - 1]:    # before the first round: warmup
            continue
        last_real[(k["r"], int(k["vt"]))] = int(k["tick"])
        k["extra"] = set()
        if k["live"] and k["r"] not in opened:
            opened.add(k["r"])
            k["extra"].add("opening")
        if any(x["r"] == k["r"] and x["att"] == k["vic"] and x["vt"] == k["at"]
               and x["vic"] != k["att"] and k["tick"] - x["tick"] <= trade_ticks for x in reals):
            k["extra"].add("trade")
        reals.append(k)
        if k["att"] in wanted:
            by[(k["att"], k["r"])].append(k)
    held = _held(bundle.tables, {k["vic"] for ks in by.values() for k in ks
                                 if k["w"] in funstats.PISTOLS})
    defuses = _defuses(bundle, mt, reals)

    out: dict[str, list[dict]] = {s: [] for s in steam_ids}
    for (sid, r), ks in by.items():
        ticks = [int(k["tick"]) for k in ks]
        flags = []
        for k in ks:
            f = {name for name, col in FLAG_COLS if funstats._num(k.get(col), 0)}
            f |= {"knife"} if is_knife(k["w"]) else {"zeus"} if k["w"] == "taser" else set()
            if k["w"] in funstats.PISTOLS:
                last = [w for t, w in held.get(k["vic"], [])
                        if 0 <= k["tick"] - t <= HELD_MAX_S * mt.tr]
                f |= {"eco"} if last and last[-1] in RIFLES else set()
            flags.append(f | k["extra"])
        side, end = mt.side_of(sid, r), mt.end[r - 1]
        ended = (reasons[r - 1] in END_REASONS and mt.winner[r - 1] == side
                 and abs(end - ticks[-1]) <= END_TICKS
                 and last_real.get((r, 5 - side)) == ticks[-1]) if side in (2, 3) else False
        p = Play(ticks, flags, clutches.get((r, sid), 0),
                 _health_at(damage, mt, sid, r, ticks[-1]), ended,
                 (sid, r) in defuses, mt.tr)
        if not is_candidate(p):
            continue
        s = score(p)
        what = label(len(ks), p.clutch)
        out[sid].append({
            "round": r, "title": f"{what} on {map_name(bundle.header.get('map'))}",
            "label": what, "score": s.final, "tier": tier(s.final), "play_score": s.play, "watch_score": s.watch,
            "reasons": s.reasons, "clutch_size": p.clutch or None,
            "health_at_last_kill": p.health, "ended_round": ended,
            "defused_under_pressure": p.defused,
            "round_start_tick": mt.start[r - 1], "round_end_tick": end,
            "kills": [{"tick": t, "weapon": k["w"],
                       "victim": {"steam_id": k["vic"], "name": names.get(k["vic"])},
                       "flags": sorted(f)} for t, k, f in zip(ticks, ks, flags)]})
    for plays in out.values():
        plays.sort(key=lambda c: (-c["score"], c["round"]))
    return out


# ------------------------------------------------------------------ the clip file

def clips_dir(events_dir: Path) -> Path:
    """clips/ sits beside events/ in the data folder."""
    return Path(events_dir).parent / "clips"


def clip_path(events_dir: Path, match_id: int) -> Path:
    return clips_dir(events_dir) / f"{int(match_id)}.json"


def write_file(events_dir: Path, match_id: int, data: dict) -> Path:
    """Written to a temporary file and renamed, so nobody reads half a file."""
    dest = clip_path(events_dir, match_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f"{dest.name}.", suffix=".tmp", dir=dest.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        for left in (4, 3, 2, 1, 0):
            try:
                os.replace(tmp, dest)
                break
            except PermissionError:      # Windows: another program is reading the old file
                if not left:
                    raise
                time.sleep(0.1)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return dest


def read_file(events_dir: Path, match_id: int, me: str) -> dict | None:
    """The match's clip file, or None when it is missing, unreadable or out of date."""
    try:
        data = json.loads(clip_path(events_dir, match_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ok = (isinstance(data, dict) and data.get("schema_version") == SCHEMA_VERSION
          and data.get("scoring_rules") == RULES and data.get("owner_steam_id") == me
          and data.get("match_id") == match_id)
    return data if ok else None


def friends(conn, match_id: int, me: str) -> dict[str, str]:
    """{steam_id: name} of People-tab people on my team, without my own other accounts."""
    return dict(conn.execute(
        "SELECT a.steam_id, p.display_name FROM match_player mp "
        "JOIN account a ON a.steam_id=mp.steam_id JOIN person p ON p.id=a.person_id "
        "WHERE mp.match_id=? AND mp.team='mine' AND a.steam_id<>? AND p.id IS NOT "
        "(SELECT person_id FROM account WHERE steam_id=?)", (match_id, me, me)))


def score_match(conn, match_id: int, me: str, events_dir: Path,
                bundle: EventBundle | None = None) -> dict | None:
    """Score one match and write its clip file. None: not a match that counts, or no
    (readable) event file. Never notifies."""
    if not db.counted(conn, match_id):
        clip_path(events_dir, match_id).unlink(missing_ok=True)
        return None
    if bundle is None:
        from cs2tracker.reparse import bundle_expect  # reparse imports importer imports clips
        bundle = read_bundle(events_dir, match_id, bundle_expect(conn, match_id))
        if bundle is None:
            return None
    started, demo, valve = conn.execute(
        "SELECT started_at, demo_path, valve_match_id FROM match WHERE id=?",
        (match_id,)).fetchone()
    mates = friends(conn, match_id, me)
    plays = find_plays(bundle, [me, *mates])
    theirs = [{"steam_id": sid, "player_name": name, **c}
              for sid, name in mates.items() for c in plays[sid]]
    theirs.sort(key=lambda c: (-c["score"], c["round"]))
    data = {
        "schema_version": SCHEMA_VERSION, "scoring_rules": RULES, "match_id": match_id,
        "valve_match_id": None if valve is None else str(valve),
        "map": bundle.header.get("map"), "date": started, "demo_path": demo,
        "tickrate": int(bundle.header.get("tick_rate") or 64), "owner_steam_id": str(me),
        "candidates": plays[me], "friend_candidates": theirs,
    }
    write_file(events_dir, match_id, data)
    return data


def get(conn, match_id: int, me: str, events_dir: Path) -> dict | None:
    """The up-to-date clip data, scored now when there is none yet."""
    return read_file(events_dir, match_id, me) or score_match(conn, match_id, me, events_dir)


def score_safely(conn, match_id: int, me: str, events_dir: Path | None,
                 bundle: EventBundle | None = None) -> None:
    """For importers: never raises; a failure is logged and leaves no outdated file."""
    if events_dir is None:
        return
    try:
        score_match(conn, match_id, me, events_dir, bundle)
    except Exception:
        log.exception("couldn't score the plays of match %s", match_id)
        remove(events_dir, match_id)


def remove(events_dir: Path | None, match_id: int) -> None:
    if events_dir is None:
        return
    try:
        clip_path(events_dir, match_id).unlink(missing_ok=True)
    except OSError:
        log.exception("couldn't remove the clip file of match %s", match_id)


def demo_deleted(conn, match_id: int, events_dir: Path) -> None:
    """The match's demo is gone: its clip file must not point at it any more."""
    try:
        data = read_file(events_dir, match_id, db.get_setting(conn, "me_steam_id"))
        if data is not None and data["demo_path"] is not None:
            write_file(events_dir, match_id, {**data, "demo_path": None})
    except Exception:
        log.exception("couldn't update the clip file of match %s", match_id)
        remove(events_dir, match_id)


def rescore_all(conn, me: str, events_dir: Path, on_progress=None) -> dict:
    """Score every match with an event file again. Never notifies."""
    ids = [r[0] for r in conn.execute("SELECT m.id FROM match m WHERE m.events_format IS NOT NULL "
                                      f"AND m.id IN ({db.COUNTED_SQL}) ORDER BY m.id")]
    done, failed = 0, []
    for i, mid in enumerate(ids, 1):
        try:
            if score_match(conn, mid, me, events_dir) is not None:
                done += 1
            else:
                failed.append(mid)
        except Exception:
            log.exception("couldn't rescore match %s", mid)
            failed.append(mid)
        if on_progress:
            on_progress(i, len(ids))
    return {"scored": done, "failed": failed}


def top(conn, me: str, events_dir: Path, limit: int = 10) -> list[dict]:
    """The owner's best plays over all scored matches (saved files only), best first."""
    out = []
    for (mid,) in conn.execute(db.COUNTED_SQL).fetchall():
        data = read_file(events_dir, mid, me)
        if data:
            out += [{**c, "match_id": mid, "map": data["map"], "date": data["date"]}
                    for c in data["candidates"]]
    out.sort(key=lambda c: c["date"] or "", reverse=True)     # ties: the newest first
    out.sort(key=lambda c: -c["score"])
    return out[:limit]


# ------------------------------------------------------------------ settings and kept demos

def threshold(conn) -> int:
    try:
        v = int(db.get_setting(conn, THRESHOLD_KEY) or THRESHOLD_DEFAULT)
    except ValueError:
        return THRESHOLD_DEFAULT
    return v if 1 <= v <= 100 else THRESHOLD_DEFAULT


def notify_on(conn) -> bool:
    return db.get_setting(conn, NOTIFY_KEY, "1") != "0"


def friends_on(conn) -> bool:
    return db.get_setting(conn, FRIENDS_KEY, "1") != "0"


def flagged(data: dict | None, limit: int) -> bool:
    """A clip-worthy play in it, mine or a friend's?"""
    return bool(data) and any(c["score"] >= limit
                              for c in data["candidates"] + data["friend_candidates"])


def keeps_demo(conn, match_id: int, events_dir: Path) -> bool:
    """Automatic demo clean-up must leave this match's demo alone: it has a clip-worthy
    play (whatever the notification switches say), or nobody could tell."""
    try:
        me = db.get_setting(conn, "me_steam_id")
        if not me:
            return True
        data = get(conn, match_id, me, events_dir)
        if data is None:
            return db.counted(conn, match_id)     # should have been scorable: keep it
        return flagged(data, threshold(conn))
    except Exception:
        log.exception("couldn't check the plays of match %s, keeping its demo", match_id)
        return True


def kept_summary(conn, events_dir: Path) -> dict:
    """{kept_demos, kept_demo_bytes}: demos on disk kept for their clip-worthy plays."""
    me, limit = db.get_setting(conn, "me_steam_id"), threshold(conn)
    n = size = 0
    for mid, p in conn.execute("SELECT id, demo_path FROM match WHERE demo_path IS NOT NULL"):
        try:
            if me and flagged(read_file(events_dir, mid, me), limit):
                size += Path(p).stat().st_size
                n += 1
        except OSError:
            continue
    return {"kept_demos": n, "kept_demo_bytes": size}


def match_view(conn, match_id: int, me: str, events_dir: Path, days: int | None) -> dict:
    """The plays of one match for the Matches page, and what happens to its demo."""
    data = get(conn, match_id, me, events_dir)
    limit = threshold(conn)
    row = conn.execute("SELECT demo_path, started_at FROM match WHERE id=?",
                       (match_id,)).fetchone()
    demo, delete_on = "gone", None
    if row and row[0] and Path(row[0]).is_file():
        started = db._parse_dt(row[1])
        if days is None or started is None:
            demo = "on_disk"
        elif keeps_demo(conn, match_id, events_dir):
            demo = "kept"
        else:
            demo, delete_on = "deletes", db._utc_iso(started + timedelta(days=days))
    plays = [{**c, "mine": True} for c in data["candidates"]] + [
        {**c, "mine": False} for c in data["friend_candidates"]] if data else []
    for c in plays:
        c["flagged"] = c["score"] >= limit
    plays.sort(key=lambda c: (-c["score"], not c["mine"], c["round"]))
    return {"plays": plays, "threshold": limit, "demo": demo, "delete_on": delete_on}


# ------------------------------------------------------------------ announcing new matches

def start_announcing(conn) -> None:
    """First start with this feature: matches played before now are never announced."""
    if not db.get_setting(conn, SINCE_KEY):
        db.set_setting(conn, SINCE_KEY, db._utc_iso(datetime.now(timezone.utc)))


def message(data: dict, limit: int, with_friends: bool) -> str | None:
    """'Clip-worthy: 3K on Nuke, round 8, score 68 (+1 more)', or None."""
    plays = [(c["score"], 1, "", c) for c in data["candidates"]]
    if with_friends:
        plays += [(c["score"], 0, f"{c['player_name']} ", c) for c in data["friend_candidates"]]
    plays = [p for p in plays if p[0] >= limit]
    if not plays:
        return None
    _, _, who, c = max(plays, key=lambda p: p[:2])            # a tie goes to me
    more = f" (+{len(plays) - 1} more)" if len(plays) > 1 else ""
    return f"Clip-worthy: {who}{c['title']}, round {c['round']}, score {c['score']}{more}"


def announce(conn, match_id: int, me: str, events_dir: Path | None, notifier) -> bool:
    """One notification for a match Update just fetched, if it has a clip-worthy play.
    Never twice for a match (also when it is deleted and fetched again), never for one
    played before start_announcing. Never raises."""
    if events_dir is None or notifier is None:
        return False
    try:
        since = db._parse_dt(db.get_setting(conn, SINCE_KEY))
        row = conn.execute("SELECT started_at, start_estimated, valve_match_id, demo_sha256 "
                           "FROM match WHERE id=?", (match_id,)).fetchone()
        if not notify_on(conn) or since is None or row is None or row[0] is None or row[1]:
            return False
        if db._parse_dt(row[0]) < since:
            return False
        data = read_file(events_dir, match_id, me)
        text = message(data, threshold(conn), friends_on(conn)) if data else None
        if text is None:
            return False
        key = f"valve:{row[2]}" if row[2] is not None else f"sha:{row[3]}"
        seen = json.loads(db.get_setting(conn, ANNOUNCED_KEY, "[]") or "[]")
        if key in seen:
            return False
        db.set_setting(conn, ANNOUNCED_KEY, json.dumps([*seen, key]))   # before showing it
        notifier(text, match_id)
        return True
    except Exception:
        log.exception("couldn't announce match %s", match_id)
        return False


def log_to_file(data_dir: Path) -> None:
    """Clip and notification problems go to <data folder>/logs/clips.log (max 2 x 500 kB)."""
    root = logging.getLogger(__name__)
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    try:
        folder = Path(data_dir) / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(folder / "clips.log", maxBytes=500_000,
                                                 backupCount=1, encoding="utf-8", delay=True)
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        root.addHandler(h)
        root.setLevel(logging.INFO)
    except OSError:
        pass
