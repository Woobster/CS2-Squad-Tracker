# CS2 Scan

Made by **Wrasko** — https://wrasko.com/game/ · Bundled with CS2 Squad Tracker with his permission.

Scores every player in your CS2 demos for wallhack (WH) and aim assistance, and looks extra closely at the people you queue with.

The scores (0–100) say how far a player stands out from everyone else in the scanned demos. They are **suspicion scores, not probabilities**. Smurfs and good players stand out too. Always check the timestamps in the demo before you judge anyone.

## Requirements

CS2 Squad Tracker by Woobster, started at least once. CS2 Scan uses the Python it downloads (with demoparser2) and the demos it fetches into CS2's replays folder. It reads the tracker's `tracker.db` read-only and never writes to the tracker's files.

## How to run

1. Start CS2 Squad Tracker (`Start.bat`) at least once.
2. Double-click `CS2 Scan.bat` in the main folder (or `Run CS2 Scan.bat` in this folder). The report opens in your browser.

CS2 Scan already ships inside the tracker download, in `Cs2scan-main` next to `runtime`.

Demos already read are kept in `results\` and are not read again. Run with `--rescan` to read everything again.

### Check what the demos offer

```
..\runtime\python.exe cs2scan.py --probe "<a .dem file>"
```

The WH checks need the property `approximate_spotted_by`.

## What it does

**Stage 1, every player in every demo**

- Saves all game events (kills, damage, shots, grenades, blinds, bomb, buys).
- **WH:** aims at and follows enemies nobody on the team can see, split by whether the enemy made sound (running, shooting) or was silent, and compared with a time-shifted control so normal pre-aim does not count; hits on enemies nobody on the team could see.
- **Aim:** time to damage, crosshair placement, flick speed, snap-and-stop, lock-on while spraying, moving long-range rifle headshots, sniper hits while moving.
- AWP players (40 %+ of their hits with a sniper) are compared with other AWP players when there are enough.

**Stage 2, queue mates** (on your team in at least 3 matches) who stand out:

- their demos are copied to `suspects\<name>_<steam id>\`
- every event is listed with date, map, round, time in round, tick and a `demo_gototick <tick>` command for the CS2 console

## How the scores work

- Continuous signals (time to damage, crosshair placement, aim on hidden enemies) are compared with the median and spread of everyone scanned.
- Rare events (snaps, lock-ons, moving long-range headshots, tracking through cover) are compared with how often they happen across everyone, so a single event does not count as extreme.
- Players with few rounds get less weight: one match counts about half.
- A player only stands out with a score of 60+ **and** at least 2 separate signals in the same score.

## Calibration

The visibility data in the demo (`approximate_spotted_by`) starts the clock late. Time to damage and crosshair placement are shown on Leetify's scale, calibrated on 35 players in 6 matches:

- Leetify TTD ≈ 0.93 × our TTD + 347 ms (correlation 0.71, about ±70 ms per match)
- Leetify crosshair placement ≈ 3.1 × ours (correlation 0.71)

All limits are at the top of `cs2scan.py`.

## Files

| File | What |
|---|---|
| `cs2scan.py` | the scan |
| `Run CS2 Scan.bat` | starts it with the tracker's Python |
| `results\` | one compressed file per demo with everything extracted |
| `suspects\` | kept demos of queue mates who stand out |
| `cs2scan_report.html` | the report |
| `cs2scan_results.json` | all numbers |
| `config.json` | optional: `{"steam_id": "...", "demo_folders": ["..."]}` |
