"""CS2 Scan v2: reads CS2 demos and scores every player for wallhack and aim assistance.

Stage 1, every player in every demo:
  - all game events are saved (kills, damage, shots, grenades, blinds, bomb, purchases...)
  - every duel is analysed with a window of several seconds before the first hit
  - wallhack signals: aiming at and following enemies that nobody on the team can see, split by
    whether the enemy made sound (running, shooting) or was silent; compared with a time-shifted
    control so ordinary pre-aim on common angles does not count
  - aim signals: time to damage, crosshair placement, flick speed, snap-and-stop, lock-on while
    spraying, rifle headshots while moving at long range, hits on enemies the shooter cannot see
  - each player gets a WH score and an aim score from 0 to 100: a suspicion score that says how
    far they stand out from everyone else scanned, not a probability

Stage 2, queue mates (on your team in at least MATE_MIN_MATCHES matches) whose scores stand out:
  - the demo is copied to suspects\\
  - every event is kept and listed with map, round, time in round, tick and a demo_gototick command

Reads CS2 demos where they lie, and tracker.db (CS2 Squad Tracker) read-only for your Steam ID, the
demo paths and who has been on your team. Writes only inside this folder.

    python cs2scan.py                      scan the demos in the replays folder(s)
    python cs2scan.py <folder or .dem ...> scan these
    python cs2scan.py --probe <file.dem>   list what a demo offers, then stop
    python cs2scan.py --rescan             read every demo again
"""
import argparse
import glob
import gzip
import hashlib
import html
import json
import math
import os
import shutil
import sqlite3
import sys
import time
import traceback
from datetime import datetime, timezone
from statistics import NormalDist

import numpy as np
import pandas as pd

VERSION = 3
HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS = os.path.join(HERE, "results")
SUSPECTS = os.path.join(HERE, "suspects")
CONFIG = os.path.join(HERE, "config.json")
STEAM_BASE = 76561197960265728

# ---------------------------------------------------------------- settings (first guesses: tune after real runs)
TICK_RATE = 64
UNITS_TO_M = 0.0254
EYE_Z, HEAD_Z, CHEST_Z = 64.0, 64.0, 44.0
RIFLES = {"ak47", "m4a1", "m4a1_silencer", "galilar", "famas", "sg556", "aug"}
SNIPERS = {"awp", "ssg08", "scar20", "g3sg1"}
NON_AIM = {"hegrenade", "molotov", "incgrenade", "inferno", "flashbang", "smokegrenade", "decoy",
           "knife", "bayonet", "taser", "world", "planted_c4", "c4"}

DUEL_WINDOW_S = 10.0        # seconds before the first hit that a duel is analysed
MOVING_UPS = 110.0          # rifle shot at this speed (units/s) or more = moving (AK-47 max is 215)
LONG_M = 20.0               # metres = long range
FIRST_BULLET_GAP_S = 0.35   # no shot from this player in this time before = a first bullet
TTD_MAX_MS = 3000           # slower than this is watching, not reacting
AUDIBLE_UPS = 140.0         # an enemy moving at least this fast makes footsteps (walking/crouching is quiet)
AUDIBLE_AFTER_SHOT_S = 2.0  # an enemy who fired this recently can be heard
AIM_CONE_MIN_DEG = 2.5      # smallest cone around a body that counts as "aiming at it"
SHIFT_S = 6.0               # time shift for the control that tells tracking from pre-aim
TRACK_MIN_S = 0.5           # following a hidden enemy at least this long = a tracking segment
TRACK_MIN_MOVE_U = 64.0     # ... while the enemy moved at least this far
TRACK_MIN_TURN_DEG = 3.0    # ... and the view turned at least this much (not a fixed pre-aim)
SNAP_PEAK_DPS = 600.0       # a turn this fast (degrees/s) right before a hit ...
SNAP_STOP_DPS = 60.0        # ... that stops this abruptly on the hit tick ...
SNAP_ERR_DEG = 1.5          # ... ending this close to the head = snap-and-stop
LOCK_MIN_TICKS = 16         # lock-on: head error stays tiny for this many ticks while spraying ...
LOCK_ERR_DEG = 1.0          # ... under this many degrees ...
LOCK_TARGET_DPS = 20.0      # ... while the target moves across the screen at least this fast
MATE_MIN_MATCHES = 3        # on your team in this many matches = someone you queue with
SUSPECT_SCORE = 60          # WH or aim score at or above this = suspect
MIN_POP = 10                # players with enough data needed before scores mean anything
SHRINK_ROUNDS = 24          # a player with this many rounds gets half weight; more rounds, more weight
MIN_SIGNALS = 2             # a suspect needs at least this many separate signals (z >= SIGNAL_Z) in the same score
SIGNAL_Z = 2.0
# smallest spread used for each signal, so a group where nearly everyone is 0 does not make tiny values look extreme
MIN_SPREAD = {"ttd": 30.0, "xhair": 0.3, "prereveal": 0.15, "hidden_aim": 0.003, "track_excess": 2.0}
AWP_SHARE = 0.40            # at least this share of a player's hits with a sniper = AWP player, compared with AWP players
# Calibration against Leetify (35 players in 6 matches, Nov 2026): the visibility data starts the clock late.
#   Leetify TTD ~= TTD_CAL_SLOPE * our TTD + TTD_CAL_OFFSET  (correlation 0.71, about +-70 ms per match)
#   Leetify crosshair placement ~= XHAIR_CAL * ours            (correlation 0.71)
TTD_CAL_SLOPE, TTD_CAL_OFFSET, XHAIR_CAL = 0.93, 347.0, 3.1

VIS_CANDIDATES = ["approximate_spotted_by", "spotted_by"]
BASE_PROPS = ["X", "Y", "Z", "yaw", "pitch", "is_alive", "team_num"]
END_PROPS = ["kills_total", "deaths_total", "assists_total", "team_num", "mvps", "score", "damage_total",
             "utility_damage_total", "headshot_kills_total", "team_rounds_total"]
ALL_EVENTS = ["player_death", "player_hurt", "weapon_fire", "player_blind", "flashbang_detonate",
              "hegrenade_detonate", "smokegrenade_detonate", "inferno_startburn", "bomb_planted",
              "bomb_defused", "bomb_exploded", "round_end", "round_freeze_end", "item_purchase",
              "weapon_reload"]


def log(*a):
    print(*a, flush=True)


def sid(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return "" if math.isnan(v) else str(int(v))
    s = str(v).strip()
    return s[:-2] if s.endswith(".0") else s


def wname(w) -> str:
    w = str(w or "").lower()
    w = w[7:] if w.startswith("weapon_") else w
    return w[:-4] if w.endswith("_off") else w


def is_head(hg) -> bool:
    return str(hg).strip().lower() in ("head", "1", "hitgroup_head")


def as_df(x) -> pd.DataFrame:
    return x if isinstance(x, pd.DataFrame) else pd.DataFrame(x or [])


def jsonable(v):
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return None if np.isnan(v) else round(float(v), 3)
    if isinstance(v, float):
        return None if math.isnan(v) else round(v, 3)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if isinstance(v, (list, tuple, np.ndarray)):
        return [jsonable(x) for x in v]
    return v


# ---------------------------------------------------------------- tracker.db (read-only)

def tracker_db_path():
    p = os.path.join(os.environ.get("APPDATA", ""), "CS2SquadTracker", "tracker.db")
    return p if os.path.isfile(p) else None


def tracker_info(me_cfg: str):
    """(me, replays folders, {steam_id: matches on my team}, {demo file name: match start}) — all optional."""
    me, folders, mates, dates = me_cfg or None, [], {}, {}
    p = tracker_db_path()
    if not p:
        return me, folders, mates, dates
    try:
        c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        if not me:
            r = c.execute("SELECT value FROM settings WHERE key='me_steam_id'").fetchone()
            me = r[0] if r else None
        paths = c.execute("SELECT demo_path, started_at FROM match WHERE demo_path IS NOT NULL").fetchall()
        folders = sorted({os.path.dirname(r[0]) for r in paths if r[0]})
        dates = {os.path.basename(r[0]): r[1] for r in paths if r[0] and r[1]}
        if me:
            for s, n in c.execute(
                    "SELECT p.steam_id, COUNT(*) FROM match_player p JOIN match_player m ON m.match_id=p.match_id "
                    "AND m.steam_id=? AND m.team=p.team WHERE p.steam_id<>? GROUP BY p.steam_id", (me, me)):
                mates[str(s)] = int(n)
        c.close()
    except sqlite3.Error as e:
        log(f"(tracker.db could not be read: {e}; going on without it)")
    return me, folders, mates, dates


def load_config():
    cfg = {"steam_id": "", "demo_folders": []}
    if os.path.isfile(CONFIG):
        try:
            with open(CONFIG, encoding="utf-8") as fh:
                cfg.update(json.load(fh))
        except (OSError, ValueError) as e:
            log(f"config.json could not be read ({e}); using defaults")
    return cfg


# ---------------------------------------------------------------- probe

def probe(path):
    from demoparser2 import DemoParser
    parser = DemoParser(path)
    log("Header:", json.dumps(parser.parse_header(), default=str)[:800])
    fz = as_df(parser.parse_event("round_freeze_end"))
    t = int(fz["tick"].iloc[min(2, len(fz) - 1)]) + 200 if len(fz) else 5000
    for prop in BASE_PROPS + VIS_CANDIDATES + END_PROPS + ["spotted", "m_bSpottedByMask", "velocity_X",
                                                           "is_walking", "ducking", "health", "active_weapon_name"]:
        try:
            df = parser.parse_ticks([prop], ticks=[t])
            log(f"  {prop:24s} OK  e.g. {df[prop].iloc[0] if prop in df and len(df) else '?'!r}")
        except Exception as e:
            log(f"  {prop:24s} --  {str(e)[:90]}")
    for ev in ("player_hurt", "weapon_fire", "player_death"):
        df = as_df(parser.parse_event(ev))
        log(f"  event {ev}: {len(df)} rows; columns {list(df.columns)}")
        if len(df):
            log("    first row:", {k: jsonable(v) for k, v in df.iloc[0].to_dict().items()})


# ---------------------------------------------------------------- geometry

def view_vec(yaw, pitch):
    y, p = np.radians(yaw), np.radians(pitch)
    return np.stack([np.cos(p) * np.cos(y), np.cos(p) * np.sin(y), -np.sin(p)], axis=-1)


def angle_between(a, b):
    na, nb = np.linalg.norm(a, axis=-1), np.linalg.norm(b, axis=-1)
    cos = np.sum(a * b, axis=-1) / np.maximum(na * nb, 1e-9)
    return np.degrees(np.arccos(np.clip(cos, -1, 1)))


def ang_diff(a, b):
    return np.abs((a - b + 180.0) % 360.0 - 180.0)


def runs(mask, max_gap=4):
    """(start, end) index pairs of True runs in a 1-D bool array, bridging gaps up to max_gap."""
    idx = np.flatnonzero(mask)
    if not len(idx):
        return []
    out, s, prev = [], idx[0], idx[0]
    for i in idx[1:]:
        if i - prev > max_gap + 1:
            out.append((s, prev))
            s = i
        prev = i
    out.append((s, prev))
    return out


# ---------------------------------------------------------------- one demo

def file_key(path):
    st = os.stat(path)
    return hashlib.sha1(f"{os.path.basename(path)}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:16]


def scan_demo(path):
    from demoparser2 import DemoParser
    parser = DemoParser(path)
    header = parser.parse_header()
    mapname = str(header.get("map_name", "?"))
    played = datetime.fromtimestamp(os.path.getmtime(path), timezone.utc).isoformat(timespec="minutes")

    # ---- every event, as is
    events = {}
    for name in ALL_EVENTS:
        try:
            df = as_df(parser.parse_event(name))
        except Exception:
            df = pd.DataFrame()
        events[name] = df

    fz = sorted(int(t) for t in events["round_freeze_end"].get("tick", []))
    re_ = sorted(int(t) for t in events["round_end"].get("tick", []))
    if not fz or not re_:
        raise RuntimeError("no rounds found")
    rounds = []
    for e in re_:
        starts = [f for f in fz if f < e and (not rounds or f > rounds[-1][1])]
        if starts:
            rounds.append((starts[-1], e))
    live = np.concatenate([np.arange(a, b + 1) for a, b in rounds])
    t0, t1 = int(live.min()), int(live.max())

    def round_of(t):
        for k, (a, b) in enumerate(rounds):
            if a <= t <= b:
                return k
        return None

    def stamp(t):
        k = round_of(t)
        if k is None:
            return {"tick": int(t), "round": None, "time": None, "goto": f"demo_gototick {int(t)}"}
        s = (t - rounds[k][0]) / TICK_RATE
        return {"tick": int(t), "round": k + 1, "time": f"{int(s // 60)}:{int(s % 60):02d}",
                "goto": f"demo_gototick {int(t)}"}

    # ---- scoreboard at the last round end
    try:
        sb = as_df(parser.parse_ticks(END_PROPS, ticks=[re_[-1]]))
    except Exception:
        sb = pd.DataFrame()

    # ---- tick data for live ticks
    vis_prop = None
    for cand in VIS_CANDIDATES:
        try:
            if cand in parser.parse_ticks([cand], ticks=[int(live[len(live) // 2])]).columns:
                vis_prop = cand
                break
        except Exception:
            pass
    log(f"    {mapname}, {len(rounds)} rounds, visibility: {vis_prop or 'NOT AVAILABLE (WH checks skipped)'}")
    tk = as_df(parser.parse_ticks(BASE_PROPS + ([vis_prop] if vis_prop else []), ticks=[int(x) for x in live]))
    tk["sid"] = tk["steamid"].map(sid)
    tk = tk[tk["sid"].str.len() > 3]
    players = sorted(tk["sid"].unique())
    P = len(players)
    pidx = {s: i for i, s in enumerate(players)}
    names = tk.groupby("sid")["name"].last().to_dict() if "name" in tk else {}
    n = t1 - t0 + 1

    def grid(col, fill=np.nan):
        a = np.full((n, P), fill, dtype=float)
        sub = tk[["tick", "sid", col]].dropna()
        a[sub["tick"].to_numpy(int) - t0, sub["sid"].map(pidx).to_numpy(int)] = sub[col].to_numpy(float)
        return a

    X, Y, Z, YAW, PITCH = grid("X"), grid("Y"), grid("Z"), grid("yaw"), grid("pitch")
    ALIVE = grid("is_alive", 0.0) > 0.5
    TEAM = grid("team_num", 0.0)
    teams = {s: int(pd.Series(TEAM[:, i][TEAM[:, i] > 0]).mode().iloc[0]) if (TEAM[:, i] > 0).any() else 0
             for s, i in pidx.items()}
    POS = np.stack([X, Y, Z], axis=-1)                      # n x P x 3
    SPEED = np.zeros((n, P))
    SPEED[1:] = np.hypot(X[1:] - X[:-1], Y[1:] - Y[:-1]) * TICK_RATE
    SPEED = np.nan_to_num(SPEED)
    AIR = np.zeros((n, P), dtype=bool)
    AIR[2:] = np.abs(Z[2:] - Z[:-2]) > 2.0
    VIEW = view_vec(YAW, PITCH)                              # n x P x 3
    TURN = np.zeros((n, P))                                  # degrees/s the view turns
    TURN[1:] = np.hypot(ang_diff(YAW[1:], YAW[:-1]), np.abs(PITCH[1:] - PITCH[:-1])) * TICK_RATE
    TURN = np.nan_to_num(TURN)

    vis = None                                               # vis[t, a, b]: a sees b
    if vis_prop:
        vis = np.zeros((n, P, P), dtype=bool)
        for t, b, lst in zip(tk["tick"].to_numpy(int), tk["sid"], tk[vis_prop]):
            if lst is None or (isinstance(lst, float) and math.isnan(lst)):
                continue
            bi = pidx.get(b)
            items = lst if hasattr(lst, "__iter__") and not isinstance(lst, str) else [lst]
            for a in items:
                ai = pidx.get(sid(a))
                if ai is not None and bi is not None:
                    vis[t - t0, ai, bi] = True

    # who fired when (for "audible" and first-bullet checks)
    fire = events["weapon_fire"]
    FIRED = np.zeros((n, P), dtype=bool)
    shots_by = {}
    if len(fire):
        for t, u, w in zip(fire["tick"].to_numpy(int), fire["user_steamid"].map(sid), fire["weapon"].map(wname)):
            if u in pidx and t0 <= t <= t1:
                FIRED[t - t0, pidx[u]] = True
                shots_by.setdefault(u, []).append((t, w))
    recent = int(AUDIBLE_AFTER_SHOT_S * TICK_RATE)
    FIRED_RECENT = np.zeros_like(FIRED)
    if FIRED.any():
        cs = np.cumsum(FIRED, axis=0)
        lag = np.vstack([np.zeros((recent, P)), cs[:-recent]]) if n > recent else np.zeros_like(cs)
        FIRED_RECENT = (cs - lag) > 0
    AUDIBLE = (SPEED >= AUDIBLE_UPS) | AIR | FIRED_RECENT

    live_mask = np.zeros(n, dtype=bool)
    for a, b in rounds:
        live_mask[a - t0:b - t0 + 1] = True

    out = {}
    for s, i in pidx.items():
        row = sb[sb["steamid"].map(sid) == s] if len(sb) else pd.DataFrame()
        board = {k: jsonable(row[k].iloc[0]) for k in END_PROPS if len(row) and k in row}
        out[s] = {"name": str(names.get(s, "?")), "team": teams[s], "board": board,
                  # aim
                  "ttd_ms": [], "xhair_deg": [], "flick_dps": [], "snaps": [], "locks": [],
                  "rifle_shots": 0, "rifle_shots_moving": 0, "rifle_hits": 0, "rifle_head": 0,
                  "sniper_hits": 0, "sniper_head": 0, "moving_sniper_hits": [], "all_hits": 0, "sniper_duels": 0,
                  "moving_long_head": [], "aimed_hits": 0, "unseen_hits": [],
                  # wallhack
                  "hidden_ticks": 0, "hidden_silent_ticks": 0, "on_hidden_silent": 0, "on_hidden_silent_shift": 0.0,
                  "on_hidden_audible": 0, "tracks": [], "prereveal_s": [], "duels": 0}

    rifle_shot_ticks = {}
    for u, lst in shots_by.items():
        i = pidx[u]
        for t, w in lst:
            if w in RIFLES and round_of(t) is not None:
                out[u]["rifle_shots"] += 1
                if SPEED[t - t0, i] >= MOVING_UPS and not AIR[t - t0, i]:
                    out[u]["rifle_shots_moving"] += 1
                rifle_shot_ticks.setdefault(u, []).append(t)
    shot_arr = {u: np.array(sorted(t for t, _ in lst)) for u, lst in shots_by.items()}

    # ---- wallhack: aiming at enemies nobody on the team can see
    if vis is not None:
        team_of = np.array([teams[s] for s in players])
        shift = int(SHIFT_S * TICK_RATE)
        for ai in range(P):
            mates = np.flatnonzero(team_of == team_of[ai])
            o = out[players[ai]]
            eye = POS[:, ai] + np.array([0, 0, EYE_Z])
            for vi in np.flatnonzero((team_of != team_of[ai]) & (team_of > 0)):
                both = live_mask & ALIVE[:, ai] & ALIVE[:, vi]
                if not both.any():
                    continue
                hidden = both & ~vis[:, mates, vi].any(axis=1)
                if not hidden.any():
                    continue
                to_v = POS[:, vi] + np.array([0, 0, CHEST_Z]) - eye
                dist = np.linalg.norm(to_v, axis=-1)
                cone = np.maximum(AIM_CONE_MIN_DEG, np.degrees(np.arctan2(24.0, np.maximum(dist, 1.0))))
                err = angle_between(VIEW[:, ai], to_v)
                on = (err <= cone) & hidden
                silent = hidden & ~AUDIBLE[:, vi]
                o["hidden_ticks"] += int(hidden.sum())
                o["hidden_silent_ticks"] += int(silent.sum())
                o["on_hidden_silent"] += int((on & silent).sum())
                o["on_hidden_audible"] += int((on & hidden & AUDIBLE[:, vi]).sum())
                # control: the same aim against where the enemy was SHIFT_S earlier / later
                ctrl = []
                for sh in (-shift, shift):
                    pv = np.roll(POS[:, vi], sh, axis=0)
                    okv = np.roll(ALIVE[:, vi], sh) & np.roll(live_mask, sh)
                    e2 = angle_between(VIEW[:, ai], pv + np.array([0, 0, CHEST_Z]) - eye)
                    d2 = np.linalg.norm(pv - POS[:, ai], axis=-1)
                    c2 = np.maximum(AIM_CONE_MIN_DEG, np.degrees(np.arctan2(24.0, np.maximum(d2, 1.0))))
                    ctrl.append(int(((e2 <= c2) & silent & okv).sum()))
                o["on_hidden_silent_shift"] += float(np.mean(ctrl))
                # tracking segments: following a silent hidden enemy who moves
                for a_, b_ in runs(on & silent):
                    if (b_ - a_ + 1) < TRACK_MIN_S * TICK_RATE:
                        continue
                    move = float(np.linalg.norm(POS[b_, vi, :2] - POS[a_, vi, :2]))
                    turn = float(np.degrees(np.arccos(np.clip(np.dot(VIEW[a_, ai], VIEW[b_, ai]), -1, 1))))
                    if move < TRACK_MIN_MOVE_U or turn < TRACK_MIN_TURN_DEG:
                        continue
                    seen_after = np.flatnonzero(vis[b_:min(n, b_ + 2 * TICK_RATE), ai, vi])
                    o["tracks"].append(dict(stamp(a_ + t0), victim=str(names.get(players[vi], "?")),
                                            seconds=round((b_ - a_ + 1) / TICK_RATE, 2),
                                            enemy_moved_m=round(move * UNITS_TO_M, 1), view_turned_deg=round(turn, 1),
                                            dist_m=round(float(dist[a_]) * UNITS_TO_M, 1),
                                            seen_within_2s=bool(len(seen_after))))

    # ---- duels: first hit of a on v in a round
    hurt = events["player_hurt"]
    first_hit = {}
    if len(hurt):
        for _, h in hurt.iterrows():
            a, v, t = sid(h.get("attacker_steamid")), sid(h.get("user_steamid")), int(h["tick"])
            w = wname(h.get("weapon"))
            if a not in pidx or v not in pidx or a == v or not (t0 <= t <= t1) or w in NON_AIM:
                continue
            ai, vi = pidx[a], pidx[v]
            if teams[a] == teams[v]:
                continue
            k = round_of(t)
            if k is None:
                continue
            o = out[a]
            head = is_head(h.get("hitgroup"))
            dist_m = float(np.linalg.norm(POS[t - t0, ai] - POS[t - t0, vi]) * UNITS_TO_M)
            if w in RIFLES:
                o["rifle_hits"] += 1
                o["rifle_head"] += head
                sp = SPEED[t - t0, ai]
                if head and dist_m >= LONG_M and sp >= MOVING_UPS and not AIR[t - t0, ai]:
                    prev = shot_arr.get(a, np.array([]))
                    first = not ((prev < t) & (prev >= t - int(FIRST_BULLET_GAP_S * TICK_RATE))).any()
                    o["moving_long_head"].append(dict(stamp(t), weapon=w, m=round(dist_m, 1), speed=round(float(sp)),
                                                      first_bullet=bool(first), victim=str(names.get(v, "?"))))
            if w in SNIPERS:
                o["sniper_hits"] += 1
                o["sniper_head"] += head
                sp = SPEED[t - t0, ai]
                if sp >= MOVING_UPS and not AIR[t - t0, ai]:
                    o["moving_sniper_hits"].append(dict(stamp(t), weapon=w, m=round(dist_m, 1), speed=round(float(sp)),
                                                        head=bool(head), victim=str(names.get(v, "?"))))
            o["all_hits"] += 1
            if vis is not None:
                o["aimed_hits"] += 1
                if not vis[max(0, t - t0 - 4):t - t0 + 1, ai, vi].any():
                    team_saw = vis[max(0, t - t0 - 4):t - t0 + 1, [j for j in range(P) if teams[players[j]] == teams[a]], vi].any()
                    o["unseen_hits"].append(dict(stamp(t), weapon=w, victim=str(names.get(v, "?")),
                                                 m=round(dist_m, 1), team_saw=bool(team_saw)))
                    continue
            first_hit.setdefault((k, a, v), (t, w))

    win = int(DUEL_WINDOW_S * TICK_RATE)
    for (k, a, v), (t, w) in first_hit.items():
        ai, vi = pidx[a], pidx[v]
        o = out[a]
        o["duels"] += 1
        if w in SNIPERS:
            o["sniper_duels"] += 1
        j = t - t0
        head_vec = POS[:, vi] + np.array([0, 0, HEAD_Z]) - (POS[:, ai] + np.array([0, 0, EYE_Z]))
        # flick and snap-and-stop
        lo = max(1, j - 8)
        peak = float(np.max(TURN[lo:j])) if j > lo else 0.0
        o["flick_dps"].append(round(peak, 1))
        err_hit = float(angle_between(VIEW[j, ai], head_vec[j]))
        if peak >= SNAP_PEAK_DPS and TURN[j, ai] <= SNAP_STOP_DPS and err_hit <= SNAP_ERR_DEG:
            o["snaps"].append(dict(stamp(t), victim=str(names.get(v, "?")), peak_dps=round(peak), err_deg=round(err_hit, 2)))
        # lock-on while spraying: head error stays tiny as the target crosses the screen
        hi = min(n - 1, j + 32)
        shots = FIRED[j:hi + 1, ai]
        okt = ALIVE[j:hi + 1, vi] & (vis[j:hi + 1, ai, vi] if vis is not None else True)
        errs = angle_between(VIEW[j:hi + 1, ai], head_vec[j:hi + 1])
        dirs = head_vec[j:hi + 1] / np.maximum(np.linalg.norm(head_vec[j:hi + 1], axis=-1, keepdims=True), 1e-9)
        tgt = np.zeros(len(dirs))
        tgt[1:] = np.degrees(np.arccos(np.clip(np.sum(dirs[1:] * dirs[:-1], axis=-1), -1, 1))) * TICK_RATE
        good = okt & (errs <= LOCK_ERR_DEG)
        if shots.sum() >= 3 and good.sum() >= LOCK_MIN_TICKS and float(np.mean(tgt[good])) >= LOCK_TARGET_DPS:
            o["locks"].append(dict(stamp(t), victim=str(names.get(v, "?")), ticks=int(good.sum()),
                                   mean_err_deg=round(float(np.mean(errs[good])), 2),
                                   target_dps=round(float(np.mean(tgt[good])), 1)))
        if vis is None:
            continue
        # reveal: start of the visibility run that holds the hit
        start = rounds[k][0] - t0
        jj = j
        while jj > j - 5 and jj > 0 and not vis[jj, ai, vi]:
            jj -= 1
        if not vis[jj, ai, vi]:
            continue
        while jj - 1 >= start and vis[jj - 1, ai, vi]:
            jj -= 1
        if jj <= start + 1:
            continue
        ttd = (j - jj) / TICK_RATE * 1000.0
        if ttd <= TTD_MAX_MS:
            o["ttd_ms"].append(round(ttd, 1))
            o["xhair_deg"].append(round(float(angle_between(VIEW[jj, ai], head_vec[jj])), 2))
        # how long before the reveal the aim was already on the enemy (behind cover)
        lo2 = max(start, jj - win)
        body = POS[lo2:jj, vi] + np.array([0, 0, CHEST_Z]) - (POS[lo2:jj, ai] + np.array([0, 0, EYE_Z]))
        if len(body):
            d = np.linalg.norm(body, axis=-1)
            cone = np.maximum(AIM_CONE_MIN_DEG, np.degrees(np.arctan2(24.0, np.maximum(d, 1.0))))
            on = angle_between(VIEW[lo2:jj, ai], body) <= cone
            r = runs(on[::-1], max_gap=2)
            o["prereveal_s"].append(round(((r[0][1] + 1) if r and r[0][0] == 0 else 0) / TICK_RATE, 2))

    return {"version": VERSION, "file": os.path.basename(path), "path": path, "map": mapname, "played": played,
            "rounds": len(rounds), "round_ticks": rounds, "visibility": vis_prop, "players": out,
            "events": {k: [{c: jsonable(x) for c, x in r.items()} for r in df.to_dict("records")]
                       for k, df in events.items() if len(df)},
            "scanned_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


# ---------------------------------------------------------------- scores across demos

def med(a):
    return float(np.median(a)) if len(a) else None


def poisson_z(obs, expected):
    """How surprising `obs` events are when `expected` were expected, as a one-sided z (0 when not more)."""
    if expected <= 0 or obs <= expected:
        return 0.0
    # P(X >= obs) for X ~ Poisson(expected)
    term, cdf = math.exp(-expected), 0.0
    for i in range(int(obs)):
        cdf += term
        term *= expected / (i + 1)
    p = max(1.0 - cdf, 1e-12)
    return max(0.0, NormalDist().inv_cdf(1.0 - p))


def binom_z(k, n, p):
    """Signed z for k successes in n tries when the population rate is p."""
    if n <= 0 or p <= 0 or p >= 1:
        return None
    return (k - n * p) / math.sqrt(n * p * (1 - p))


def aggregate(results, me, mates_db):
    per = {}
    for r in results:
        for s, p in r["players"].items():
            a = per.setdefault(s, {"steam_id": s, "names": [], "demos": [], "ttd_ms": [], "xhair_deg": [],
                                   "flick_dps": [], "snaps": [], "locks": [], "moving_long_head": [],
                                   "moving_sniper_hits": [], "unseen_hits": [], "tracks": [], "prereveal_s": [],
                                   "rifle_shots": 0, "rifle_shots_moving": 0, "rifle_hits": 0, "rifle_head": 0,
                                   "sniper_hits": 0, "sniper_head": 0, "all_hits": 0, "sniper_duels": 0,
                                   "aimed_hits": 0, "hidden_ticks": 0, "hidden_silent_ticks": 0, "on_hidden_silent": 0,
                                   "on_hidden_silent_shift": 0.0, "on_hidden_audible": 0, "duels": 0,
                                   "rounds": 0, "with_me": 0})
            if p["name"] not in a["names"]:
                a["names"].append(p["name"])
            a["demos"].append({"file": r["file"], "map": r["map"], "played": r["played"], "path": r.get("path")})
            a["rounds"] += r["rounds"]
            for k in ("ttd_ms", "xhair_deg", "flick_dps", "prereveal_s"):
                a[k] += p.get(k, [])
            for k in ("snaps", "locks", "moving_long_head", "moving_sniper_hits", "unseen_hits", "tracks"):
                a[k] += [dict(e, map=r["map"], file=r["file"], played=r["played"]) for e in p.get(k, [])]
            for k in ("rifle_shots", "rifle_shots_moving", "rifle_hits", "rifle_head", "sniper_hits", "sniper_head",
                      "all_hits", "sniper_duels", "aimed_hits", "hidden_ticks", "hidden_silent_ticks",
                      "on_hidden_silent", "on_hidden_silent_shift", "on_hidden_audible", "duels"):
                a[k] += p.get(k, 0)
            if me and me in r["players"] and r["players"][me]["team"] == p["team"] and s != me:
                a["with_me"] += 1
    rows = list(per.values())

    # population rates for the rare / count-based signals
    tot = lambda k: sum(r[k] for r in rows)
    tot_len = lambda k: sum(len(r[k]) for r in rows)
    rate = {
        "snaps": tot_len("snaps") / max(1, tot("duels")),
        "locks": tot_len("locks") / max(1, tot("duels")),
        "moving_long_hs": tot_len("moving_long_head") / max(1, tot("rifle_hits")),
        "moving_sniper": tot_len("moving_sniper_hits") / max(1, tot("sniper_hits")),
        "tracks": tot_len("tracks") / max(1, tot("rounds")),
        "unseen_solo": sum(sum(1 for x in r["unseen_hits"] if not x["team_saw"]) for r in rows) / max(1, tot("aimed_hits")),
        "rifle_hs": tot("rifle_head") / max(1, tot("rifle_hits")),
        "sniper_hs": tot("sniper_head") / max(1, tot("sniper_hits")),
    }

    for a in rows:
        a["is_me"] = a["steam_id"] == me
        a["with_me_total"] = max(a["with_me"], mates_db.get(a["steam_id"], 0))
        a["is_mate"] = (not a["is_me"]) and a["with_me_total"] >= MATE_MIN_MATCHES
        a["role"] = "awp" if a["all_hits"] >= 10 and a["sniper_hits"] / a["all_hits"] >= AWP_SHARE else "rifle"
        ttd = med(a["ttd_ms"])
        xh = med(a["xhair_deg"])
        a["m"] = {
            "ttd": ttd, "xhair": xh, "flick": med(a["flick_dps"]),
            "ttd_leetify": ttd * TTD_CAL_SLOPE + TTD_CAL_OFFSET if ttd is not None else None,
            "xhair_leetify": xh * XHAIR_CAL if xh is not None else None,
            "rifle_hs": a["rifle_head"] / a["rifle_hits"] if a["rifle_hits"] else None,
            "unseen_solo": sum(1 for x in a["unseen_hits"] if not x["team_saw"]) / a["aimed_hits"] if a["aimed_hits"] else None,
            "track_ratio": ((a["on_hidden_silent"] + 1) / (a["on_hidden_silent_shift"] + 1)) if a["hidden_silent_ticks"] >= 2000 else None,
            # how many standard errors above the time-shifted control
            "track_excess": ((a["on_hidden_silent"] - a["on_hidden_silent_shift"]) / math.sqrt(a["on_hidden_silent_shift"] + 1))
                            if a["hidden_silent_ticks"] >= 2000 else None,
            "hidden_aim": a["on_hidden_silent"] / a["hidden_silent_ticks"] if a["hidden_silent_ticks"] >= 2000 else None,
            "prereveal": med(a["prereveal_s"]),
        }

    # continuous signals: robust z against the player's own group (AWP players vs AWP players when there are enough)
    continuous = {"ttd": -1, "xhair": -1, "track_excess": 1, "hidden_aim": 1, "prereveal": 1}
    stats = {}

    def group_stats(key, role):
        if (key, role) in stats:
            return stats[(key, role)]
        pool = [r["m"][key] for r in rows if r["m"][key] is not None and r["role"] == role]
        if len(pool) < MIN_POP:
            pool = [r["m"][key] for r in rows if r["m"][key] is not None]
        res = None
        if len(pool) >= MIN_POP:
            vals = np.array(pool, dtype=float)
            mdn = float(np.median(vals))
            mad = float(np.median(np.abs(vals - mdn))) * 1.4826
            res = (mdn, max(mad, 0.25 * abs(mdn), float(np.std(vals)) * 0.5, MIN_SPREAD.get(key, 1e-6)))
        stats[(key, role)] = res
        return res

    comps = {"wh": [("track_excess", 3), ("hidden_aim", 2), ("tracks", 3), ("unseen_solo", 2), ("prereveal", 1)],
             "aim": [("ttd", 2), ("xhair", 2), ("snaps", 2), ("locks", 3), ("moving_long_hs", 2),
                     ("moving_sniper", 2), ("rifle_hs", 1)]}
    for r in rows:
        z = {}
        for key, sign in continuous.items():
            g = group_stats(key, r["role"])
            v = r["m"][key]
            if g is not None and v is not None:
                z[key] = sign * (v - g[0]) / g[1]
        # rare events: how surprising the count is, given the population rate and this player's exposure
        z["snaps"] = poisson_z(len(r["snaps"]), rate["snaps"] * r["duels"]) if r["duels"] >= 5 else None
        z["locks"] = poisson_z(len(r["locks"]), rate["locks"] * r["duels"]) if r["duels"] >= 5 else None
        z["moving_long_hs"] = poisson_z(len(r["moving_long_head"]), rate["moving_long_hs"] * r["rifle_hits"]) if r["rifle_hits"] >= 5 else None
        z["moving_sniper"] = poisson_z(len(r["moving_sniper_hits"]), rate["moving_sniper"] * r["sniper_hits"]) if r["sniper_hits"] >= 5 else None
        z["tracks"] = poisson_z(len(r["tracks"]), rate["tracks"] * r["rounds"]) if r["rounds"] >= 10 else None
        # proportions: binomial against the population rate (sample size is built in)
        z["unseen_solo"] = binom_z(sum(1 for x in r["unseen_hits"] if not x["team_saw"]), r["aimed_hits"], rate["unseen_solo"]) if r["aimed_hits"] >= 10 else None
        z["rifle_hs"] = binom_z(r["rifle_head"], r["rifle_hits"], rate["rifle_hs"]) if r["rifle_hits"] >= 10 else None
        r["z"] = {k: round(v, 2) for k, v in z.items() if v is not None}
        # few rounds = less weight: one match counts about half
        weight = r["rounds"] / (r["rounds"] + SHRINK_ROUNDS)
        r["weight"] = round(weight, 2)
        r["scores"], r["signals"] = {}, {}
        for kind, lst in comps.items():
            num = den = top = 0.0
            sig = []
            for key, w in lst:
                if key not in r["z"]:
                    continue
                zc = min(max(r["z"][key], 0.0), 6.0)
                num += w * zc
                den += w
                top = max(top, zc)
                if zc >= SIGNAL_Z:
                    sig.append(key)
            strength = (0.5 * top + 0.5 * (num / den)) * weight if den else 0.0
            r["scores"][kind] = round(100 * (1 - math.exp(-strength / 2.5))) if den >= 3 else None
            r["signals"][kind] = sig
        r["suspect"] = any((r["scores"][k] or 0) >= SUSPECT_SCORE and len(r["signals"][k]) >= MIN_SIGNALS
                           for k in r["scores"])
    rows.sort(key=lambda r: -max(r["scores"].get("wh") or 0, r["scores"].get("aim") or 0))
    flat = {f"{k}|{role}": {"median": v[0], "spread": v[1]} for (k, role), v in stats.items() if v}
    flat.update({f"rate|{k}": v for k, v in rate.items()})
    return rows, flat


# ---------------------------------------------------------------- deep pass for suspected queue mates

def keep_demos(r):
    folder = os.path.join(SUSPECTS, f"{safe(r['names'][-1])}_{r['steam_id']}")
    os.makedirs(folder, exist_ok=True)
    kept = []
    for d in r["demos"]:
        src = d.get("path")
        if src and os.path.isfile(src):
            dst = os.path.join(folder, os.path.basename(src))
            if not (os.path.isfile(dst) and os.path.getsize(dst) == os.path.getsize(src)):
                shutil.copy2(src, dst)
            kept.append(dst)
    return folder, kept


def safe(s):
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in s)[:40] or "player"


# ---------------------------------------------------------------- report

LABELS = {"track_excess": "follows hidden enemies", "hidden_aim": "aim on hidden enemies", "tracks": "tracking through cover",
          "unseen_solo": "hits without sight", "prereveal": "aim on enemy before reveal", "ttd": "time to damage",
          "xhair": "crosshair placement", "snaps": "snap-and-stop", "locks": "lock-on", "moving_long_hs": "moving long HS",
          "moving_sniper": "moving sniper hits", "rifle_hs": "rifle HS rate"}


def report(rows, stats, results, path, me):
    e = html.escape
    f = lambda v, d=0, s="": "–" if v is None else f"{v:.{d}f}{s}"
    pc = lambda v: "–" if v is None else f"{v * 100:.0f} %"
    sc = lambda v: "–" if v is None else str(v)
    vis_ok = sum(1 for r in results if r["visibility"])

    def ev_rows(r):
        items = []
        for x in r["tracks"]:
            items.append((x, "WH", f"followed {e(x['victim'])} through cover for {x['seconds']} s "
                                   f"(enemy moved {x['enemy_moved_m']} m, view turned {x['view_turned_deg']}°, {x['dist_m']} m away)"
                                   + (", then saw him within 2 s" if x["seen_within_2s"] else "")))
        for x in r["unseen_hits"]:
            items.append((x, "WH", f"hit {e(x['victim'])} with {e(x['weapon'])} at {x['m']} m without seeing him"
                                   + (" (a teammate saw him)" if x["team_saw"] else " (nobody on the team saw him)")))
        for x in r["snaps"]:
            items.append((x, "Aim", f"snap-and-stop on {e(x['victim'])}: {x['peak_dps']}°/s then still, {x['err_deg']}° off the head"))
        for x in r["locks"]:
            items.append((x, "Aim", f"locked on {e(x['victim'])}'s head for {x['ticks']} ticks while he moved "
                                    f"{x['target_dps']}°/s (avg {x['mean_err_deg']}° off)"))
        for x in r["moving_sniper_hits"]:
            items.append((x, "Aim", f"{e(x['weapon'])} hit{' (head)' if x['head'] else ''} on {e(x['victim'])} at {x['m']} m "
                                    f"while moving {x['speed']} u/s"))
        for x in r["moving_long_head"]:
            items.append((x, "Aim", f"{e(x['weapon'])} headshot on {e(x['victim'])} at {x['m']} m while moving {x['speed']} u/s"
                                    + (" (first bullet)" if x["first_bullet"] else "")))
        items.sort(key=lambda it: (it[0]["played"], it[0]["tick"]))
        return "".join(f"<tr><td>{e(x['played'][:10])}</td><td title='{e(x['file'])}'>{e(x['map'])}</td><td>{x['round'] or '–'}</td>"
                       f"<td>{x['time'] or '–'}</td><td>{x['tick']}</td><td><span class=tag>{k}</span> {txt}</td>"
                       f"<td><code>{e(x['goto'])}</code></td></tr>" for x, k, txt in items)

    def card(r, deep):
        m = r["m"]
        parts = [f"<div class=card><h3>{e(' / '.join(r['names']))}{' (you)' if r['is_me'] else ''}</h3>",
                 f"<p class=sub>Steam ID {e(r['steam_id'])} · {len(r['demos'])} scanned demo(s) · on your team in "
                 f"{r['with_me_total']} match(es) · <a href='https://steamcommunity.com/profiles/{e(r['steam_id'])}'>profile</a></p>",
                 f"<div class=scores><div><b>{sc(r['scores'].get('wh'))}</b><span>WH score</span></div>"
                 f"<div><b>{sc(r['scores'].get('aim'))}</b><span>Aim score</span></div>"
                 f"<div><b>{'AWP' if r['role'] == 'awp' else 'Rifle'}</b><span>compared with</span></div>"
                 f"<div><b>{r['rounds']}</b><span>rounds (weight {r['weight']})</span></div></div>",
                 f"<p class=sub>Signals that stand out: WH {e(', '.join(LABELS.get(x, x) for x in r['signals']['wh']) or 'none')} · "
                 f"Aim {e(', '.join(LABELS.get(x, x) for x in r['signals']['aim']) or 'none')}</p>",
                 "<table class=kv>",
                 f"<tr><td>Follows hidden, silent enemies vs control</td><td>{f(m['track_ratio'], 2)}× <span class=sub>(1.0 = chance)</span></td></tr>",
                 f"<tr><td>Tracking segments through cover</td><td>{len(r['tracks'])} ({f(len(r['tracks']) / max(1, r['rounds']) * 24, 1)} per 24 rounds)</td></tr>",
                 f"<tr><td>Hits without sight (nobody on team saw)</td><td>{len(r['unseen_hits'])} ({pc(m['unseen_solo'])})</td></tr>",
                 f"<tr><td>Aim on enemy before reveal</td><td>{f(m['prereveal'], 2, ' s')} median</td></tr>",
                 f"<tr><td>Time to damage</td><td>≈ {f(m['ttd_leetify'], 0, ' ms')} on Leetify's scale "
                 f"<span class=sub>(raw {f(m['ttd'], 0, ' ms')}, median over {len(r['ttd_ms'])} duels)</span></td></tr>",
                 f"<tr><td>Crosshair placement</td><td>≈ {f(m['xhair_leetify'], 1, '°')} on Leetify's scale "
                 f"<span class=sub>(raw {f(m['xhair'], 1, '°')})</span></td></tr>",
                 f"<tr><td>Snap-and-stop / lock-on</td><td>{len(r['snaps'])} / {len(r['locks'])} of {r['duels']} duels</td></tr>",
                 f"<tr><td>Moving long-range rifle headshots</td><td>{len(r['moving_long_head'])}</td></tr>",
                 f"<tr><td>Sniper hits while moving</td><td>{len(r['moving_sniper_hits'])} of {r['sniper_hits']} sniper hits</td></tr>",
                 f"<tr><td>Rifle headshot rate</td><td>{pc(m['rifle_hs'])} ({r['rifle_head']}/{r['rifle_hits']})</td></tr>",
                 "</table>"]
        if deep:
            parts.append(f"<p class=sub>Demos kept in: {e(r.get('kept_folder') or '–')}</p>")
            body = ev_rows(r)
            parts.append("<h4>Everything, with timestamps</h4>" + (
                "<div class=scroll><table class=ev><thead><tr><th>Date</th><th>Map</th><th>Round</th><th>Time</th>"
                "<th>Tick</th><th>What</th><th>In CS2 console</th></tr></thead><tbody>" + body + "</tbody></table></div>"
                if body else "<p class=sub>No single events, only averages.</p>"))
        parts.append("</div>")
        return "".join(parts)

    mates = [r for r in rows if r["is_mate"]]
    sus_mates = [r for r in mates if r["suspect"]]
    others = [r for r in rows if r["suspect"] and not r["is_mate"] and not r["is_me"]]
    body = [f"<h1>CS2 Scan</h1><p class=sub>{len(results)} demos · {len(rows)} players · visibility data in "
            f"{vis_ok} of {len(results)} demos · {datetime.now():%d %b %Y %H:%M} · "
            "by <a href='https://wrasko.com/game/'>Wrasko</a></p>",
            "<p class=note>The WH and aim scores (0–100) say how far a player stands out from everyone else in the "
            "scanned demos. They are suspicion scores, not probabilities: smurfs and simply good players stand out "
            "too, and a few matches is a small sample. Players with few rounds get less weight, and a player only counts "
            f"as standing out with a score of {SUSPECT_SCORE}+ backed by at least {MIN_SIGNALS} separate signals. TTD and "
            "crosshair placement are shown on Leetify's scale (calibrated on 6 matches; about ±70 ms). "
            "Open the demo and check the timestamps before you judge anyone.</p>"]
    body.append(f"<h2>Queue mates who stand out ({len(sus_mates)})</h2>")
    body.append("".join(card(r, True) for r in sus_mates) or "<p>None of the people you queue with stand out.</p>")
    body.append(f"<h2>Other players who stand out ({len(others)})</h2>")
    body.append("".join(card(r, False) for r in others) or "<p>No one else stands out.</p>")
    body.append(f"<h2>Your queue mates ({len(mates)})</h2><p class=sub>On your team in at least {MATE_MIN_MATCHES} matches.</p>")
    hdr = ["Player", "Role", "Demos", "Rounds", "WH", "Aim", "Track×", "Tracks", "Unseen", "TTD ≈Leetify", "Crosshair ≈Leetify",
           "Snaps", "Locks", "Moving long HS", "Moving sniper", "Rifle HS"]

    def table(rs):
        trs = "".join("<tr" + (" class=me" if r["is_me"] else (" class=sus" if r["suspect"] else "")) + ">" + "".join(
            f"<td>{c}</td>" for c in [e(r["names"][-1]) + (" (you)" if r["is_me"] else ""), r["role"].upper(), len(r["demos"]),
                                      r["rounds"], sc(r["scores"].get("wh")), sc(r["scores"].get("aim")),
                                      f(r["m"]["track_ratio"], 2), len(r["tracks"]), len(r["unseen_hits"]),
                                      f(r["m"]["ttd_leetify"], 0, " ms"), f(r["m"]["xhair_leetify"], 1, "°"), len(r["snaps"]),
                                      len(r["locks"]), len(r["moving_long_head"]), len(r["moving_sniper_hits"]),
                                      pc(r["m"]["rifle_hs"])]) + "</tr>" for r in rs)
        return ("<div class=scroll><table><thead><tr>" + "".join(f"<th>{h}</th>" for h in hdr) +
                "</tr></thead><tbody>" + trs + "</tbody></table></div>")
    body.append(table(mates) if mates else "<p class=sub>No queue mates found yet.</p>")
    body.append("<h2>Everyone</h2>" + table(rows))
    body.append("<h2>Demos</h2><ul class=small>" + "".join(
        f"<li>{e(r['played'][:16])} · {e(r['file'])} · {e(r['map'])} · {r['rounds']} rounds · visibility: {e(str(r['visibility']))}</li>"
        for r in results) + "</ul>")
    css = """body{margin:0;padding:24px;background:#0b0b0b;color:#efefef;font:14px/1.5 system-ui,Segoe UI,sans-serif}
h1{margin:0;font-size:22px}h2{font-size:16px;margin:30px 0 8px}h3{margin:0;font-size:16px}h4{margin:14px 0 6px;font-size:13.5px}
.sub{color:#9c9c9c;font-size:12.5px}.note{background:#222;border-radius:8px;padding:10px 12px;max-width:960px}
.card{background:#191919;border:1px solid rgba(255,255,255,.1);border-radius:10px;padding:14px 16px;margin:12px 0}
.scores{display:flex;gap:12px;margin:8px 0}.scores div{background:#222;border-radius:8px;padding:8px 14px;min-width:90px}
.scores b{display:block;font-size:24px}.scores span{color:#9c9c9c;font-size:12px}
.kv td{padding:3px 12px 3px 0;border:0;text-align:left}a{color:#6aabf1}code{color:#9dc8f7}
.tag{display:inline-block;background:#303030;border-radius:4px;padding:0 6px;font-size:11px;margin-right:4px}
.scroll{overflow:auto;max-height:70vh}table{border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{padding:5px 9px;border-bottom:1px solid #303030;text-align:right;white-space:nowrap}.ev td:nth-child(6){text-align:left;white-space:normal;min-width:380px}
th{position:sticky;top:0;background:#191919;color:#9c9c9c;font-weight:500;font-size:12px}
td:first-child,th:first-child{text-align:left}tr.me td{background:#1b2a3d}tr.sus td{background:#3a1d1d}.small li{color:#9c9c9c;font-size:12.5px}"""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("<!DOCTYPE html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,"
                 f"initial-scale=1'><title>CS2 Scan</title><style>{css}</style></head><body>{''.join(body)}</body></html>")


# ---------------------------------------------------------------- main

def find_demos(paths):
    files = []
    for p in paths:
        if os.path.isdir(p):
            files += glob.glob(os.path.join(p, "*.dem"))
        elif os.path.isfile(p) and p.lower().endswith(".dem"):
            files.append(p)
    return sorted(set(os.path.abspath(f) for f in files), key=os.path.getmtime)


def load_result(path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Score CS2 demo players for wallhack and aim assistance.")
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--probe", metavar="DEMO")
    ap.add_argument("--rescan", action="store_true")
    a = ap.parse_args(argv)
    try:
        import demoparser2  # noqa: F401
    except ImportError:
        log("demoparser2 is missing: run this with CS2 Squad Tracker's Python (see Run CS2 Scan.bat).")
        return 2
    if a.probe:
        probe(a.probe)
        return 0
    cfg = load_config()
    me, folders, mates_db, dates = tracker_info(cfg.get("steam_id", ""))
    demos = find_demos(a.paths or (cfg.get("demo_folders") or folders))
    os.makedirs(RESULTS, exist_ok=True)
    results, failed = [], []
    log(f"{len(demos)} demo(s) found.")
    for i, d in enumerate(demos, 1):
        rp = os.path.join(RESULTS, file_key(d) + ".json.gz")
        if not a.rescan and os.path.isfile(rp):
            try:
                r = load_result(rp)
                if r.get("version") == VERSION:
                    r["path"] = d
                    results.append(r)
                    continue
            except (OSError, ValueError):
                pass
        log(f"[{i}/{len(demos)}] {os.path.basename(d)}")
        t = time.time()
        try:
            r = scan_demo(d)
        except Exception as ex:
            log(f"    FAILED: {ex}")
            traceback.print_exc()
            failed.append(os.path.basename(d))
            continue
        with gzip.open(rp, "wt", encoding="utf-8") as fh:
            json.dump(r, fh)
        results.append(r)
        log(f"    done in {time.time() - t:.0f} s")
    # results of demos that are gone from disk still count
    have = {os.path.basename(r["file"]) for r in results}
    for rp in glob.glob(os.path.join(RESULTS, "*.json.gz")):
        try:
            r = load_result(rp)
        except (OSError, ValueError):
            continue
        if r.get("version") == VERSION and r["file"] not in have:
            r["path"] = None
            results.append(r)
            have.add(r["file"])
    if not results:
        log("Nothing to report. Point the scan at a folder with .dem files.")
        return 1
    # the real match time from the tracker; the file time is only when the demo was downloaded
    for r in results:
        when = dates.get(r["file"])
        if when:
            try:
                r["played"] = datetime.fromisoformat(when).astimezone().isoformat(timespec="minutes")
            except ValueError:
                pass
    rows, stats = aggregate(results, me, mates_db)
    for r in rows:
        if r["is_mate"] and r["suspect"]:
            r["kept_folder"], kept = keep_demos(r)
            log(f"Queue mate stands out: {r['names'][-1]} — {len(kept)} demo(s) kept in {r['kept_folder']}")
    with open(os.path.join(HERE, "cs2scan_results.json"), "w", encoding="utf-8") as fh:
        json.dump({"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "me": me,
                   "population": stats,
                   "players": rows}, fh, ensure_ascii=False, default=jsonable)
    out = os.path.join(HERE, "cs2scan_report.html")
    report(rows, stats, results, out, me)
    log(f"\n{sum(1 for r in rows if r['suspect'])} of {len(rows)} players stand out "
        f"({sum(1 for r in rows if r['suspect'] and r['is_mate'])} of them queue mates).")
    if failed:
        log(f"{len(failed)} demo(s) failed: {', '.join(failed)}")
    log(f"Report: {out}")
    try:
        os.startfile(out)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
