# Clip files (`clips/<match id>.json`)

Written by CS2 Squad Tracker to `%APPDATA%\CS2SquadTracker\clips\`, for other programs to read.
Each file is written to a `.tmp` file and renamed, so a `.json` file is always complete. Ignore
`*.tmp`. Open the file, read it and close it: Windows can't replace a file that is held open.

A file is replaced when the match is read or scored again, and removed with its match.

| Field | Meaning |
|---|---|
| `schema_version` | `1`. Raised when a field changes meaning or goes away. New fields can appear without it. |
| `scoring_rules` | Fingerprint of the scoring numbers used. Only the app needs it. |
| `match_id` | The app's match number (also the file name). |
| `valve_match_id` | Valve's match ID as a string, or null. |
| `map`, `date` | `de_nuke`; the start in UTC, ISO 8601. |
| `demo_path` | Full path of the `.dem`, or null when the app has deleted it. Check that the file exists: other programs can delete it too. |
| `tickrate` | Ticks per second (64). |
| `owner_steam_id` | The app owner's SteamID64, as a string. |
| `candidates` | The owner's plays, best first. Can be empty. |
| `friend_candidates` | The same for friends on the owner's team, plus `steam_id` (string) and `player_name`. |

All scored plays are listed, not only the clip-worthy ones: filter on `score`.

Each play:

| Field | Meaning |
|---|---|
| `round` | Round number, from 1. |
| `title`, `label` | `3K on Nuke`, `3K`. |
| `score`, `play_score`, `watch_score` | 0–100. `score` is the average of the other two, rounded. |
| `tier` | `Banger` (80+), `Strong` (60–79), `Solid` (40–59) or `Standard`. |
| `reasons` | List of `{score: "play" or "watch", points, text}`. |
| `clutch_size` | N of a won 1vN (2 or more), else null. |
| `health_at_last_kill` | 0–100; 0 = already dead (a grenade kill, for example). |
| `ended_round` | The last kill ended the round. |
| `defused_under_pressure` | Defused the bomb with an enemy alive. |
| `round_start_tick`, `round_end_tick` | The round's bounds. A kill can be slightly after the end. |
| `kills` | In order: `tick`, `weapon`, `victim` `{steam_id, name}` and `flags`. |

Flags: `headshot`, `noscope`, `wallbang`, `smoke`, `blind`, `in_air`, `knife`, `zeus`,
`opening` (the round's first kill), `trade` (killed a teammate's killer within 2 seconds), `eco`
(pistol kill on someone holding a rifle or sniper; the victim's weapon is sampled once a second).
