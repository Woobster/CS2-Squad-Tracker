# More roasts, gender-neutral wording — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add roasts 21–35 and make every roast text gender-neutral, shipped as v1.3.4.

**Architecture:** New entries in `data/roasts.json` with their placeholder cases in `roasts._vars`, the same pattern as the current 20. The few values the new triggers need (grenade counts, damage per grenade, closest metres, deaths per match, kills vs rounds survived) are derived once in `awards.derive`, so roasts read them like any other totals key.

**Tech Stack:** Python 3, pytest. Run tests from the repo root: `python -m pytest -q tests`.

**Spec:** `docs/superpowers/specs/2026-12-05-more-roasts-design.md`

## Global Constraints

- No roast text (trash or friendly) contains he, his, him, he's, he'd, himself, she, her, hers, herself as a whole word.
- New ids are 21–35, texts and triggers exactly as in the spec table.
- Reworded trash lines for 1, 3, 11, 14, 19 exactly as in the spec. Their friendly lines don't change.
- At most 2 roasts, never both about the same person (unchanged).
- `APP_VERSION = "1.3.4"`, zip `CS2SquadTracker-v1.3.4.zip`.

## Review Focus

1. Roast 21 with exactly 1 team kill must read "1 teammate", not "1 teammates". Pinned in Task 1.
2. Roast 31 when nobody has a kill this session (`closest` is None): no crash, no roast. Pinned in Task 1.
3. Roast 24 when no HE or molotov was thrown (division by zero): damage per grenade is None, no roast. Pinned in Task 1.
4. Roast 32 with only one ticked person (`top` needs 2+): never fires. Pinned in Task 1.
5. Old totals rows missing a new key (event files from an older fun-stats format): `candidates` must skip, not raise. Pinned in Task 1 by running `candidates` on totals with only `matches` and `rounds_played`.

---

### Task 1: Roasts 21–35 and neutral wording

**Files:**
- Modify: `app/cs2tracker/data/roasts.json` (texts of 1, 3, 11, 14, 19; append 21–35)
- Modify: `app/cs2tracker/awards.py` (`derive`, `RATE_STATS`)
- Modify: `app/cs2tracker/roasts.py` (`_vars` cases 21–35; docstring "20 templates" → "35 templates")
- Test: `tests/test_roasts_more.py`

**Interfaces:**
- Produces in `awards.derive(t)` (all None-safe; None when the input is missing or the divisor is 0):
  - `decoys_thrown` = `nades_thrown["decoy"]`, `molotovs_thrown` = `nades_thrown["molotov"]`, `he_molotov_thrown` = he + molotov (ints, 0 when missing);
  - `util_dmg_per_nade` = `utility_dmg / he_molotov_thrown` (None if 0 thrown);
  - `closest_m` = `closest["m"]` (None if no closest);
  - `deaths_per_match` = `deaths / matches`;
  - `kills_minus_survived` = `kills - rounds_survived`.
- `RATE_STATS` gains `util_dmg_per_nade`, `closest_m`, `deaths_per_match`.
- JSON entries for 21–35 (`stat`, `when`, `needs`, `rate`):
  - 21 `team_kills >= 1`; 22 `decoys_thrown >= 3`; 23 `molotovs_thrown >= 10`;
  - 24 `he_molotov_thrown >= 10`, needs `util_dmg_per_nade <= 10`;
  - 25 `avg_time_alive_s <= 35`, `rate: true`;
  - 26 `weapons_dropped_to_enemies >= 3`; 27 `taser_buys >= 2`, needs `zeus_kills <= 0`;
  - 28 `blind_kills >= 2`; 29 `noscope_kills >= 1`; 30 `ninja_defuses >= 1`;
  - 31 `closest_m <= 1.0`; 32 `deaths` op `top`, needs `deaths_per_match >= 19`;
  - 33 `rounds_survived >= 8`, needs `kills_minus_survived <= 0`;
  - 34 `flash_assists >= 5`; 35 `plants >= 8`.
- `_vars` placeholders: 21 `{n, s}` (`s` = "" if n == 1 else "s"); 24 `{n: he_molotov_thrown, dmg: utility_dmg}`; 25 `{s: avg_time_alive_s}` with 1 decimal dropped when whole (use `fmt_num` on `round(v)`) ; 31 `{m}` formatted `f"{v:.1f}"`; 33 `{n: rounds_survived, k: kills}`; 29 and 30 `{}`; all others `{n: <stat>}`.

- [ ] **Step 1: Write the failing tests** in `tests/test_roasts_more.py`. Helper `tot(**raw)` builds `{"matches": 1, "rounds_played": 24, **raw}` and returns `awards.derive(...)`. Use `roasts.candidates(totals, played={1:1,2:1}, total=1, context={})` and `roasts.render(c, {1:"Ann",2:"Bo"}, level)`.
  - `test_no_gendered_words`: every template, both levels, regex `(?i)\b(he|his|him|he's|he'd|himself|she|her|hers|herself)\b` finds nothing.
  - `test_ids_are_1_to_35`: ids == list(range(1, 36)).
  - `test_reworded_trash`: the 5 trash lines equal the spec text.
  - `test_new_roast_fires[21..35]` (parametrized): person 1 exactly at the trigger, person 2 at zero/neutral → a candidate with that id about person 1; its trash render equals the spec line filled in (e.g. 21 with `team_kills=1` → `"Ann killed 1 teammate. Wrong team, right aim."`; 31 with `closest={"m":0.6,...}` → `"Ann got a kill from 0.6 m away. That's not a gunfight, that's a hug."`), and its friendly render equals the spec friendly line.
  - `test_new_roast_silent_below[21..35]`: one step short of the trigger (or failing its `needs`) → no candidate with that id.
  - `test_team_kills_plural`: `team_kills=3` → "killed 3 teammates."
  - `test_closest_none_no_roast`, `test_no_nades_no_roast_24`, `test_deaths_top_needs_two_people` (one ticked person with 40 deaths → no 32).
  - `test_sparse_totals_no_crash`: `candidates({1: tot(), 2: tot()}, ...)` returns a list without raising.
- [ ] **Step 2: Run** `python -m pytest -q tests/test_roasts_more.py` → FAIL (ids stop at 20, wording).
- [ ] **Step 3: Implement** the JSON edits, `derive` additions, `RATE_STATS`, and `_vars` cases per Interfaces.
- [ ] **Step 4: Run** `python -m pytest -q tests` → all pass (109 passed before this change, plus the new ones).
- [ ] **Step 5: Commit** `feat: 15 more roasts, gender-neutral roast wording`.

### Task 2: Version 1.3.4

**Files:**
- Modify: `app/cs2tracker/app.py` (`APP_VERSION = "1.3.4"`), `README.txt` (new `WHAT'S NEW IN V1.3.4` section above v1.3.3), `tests/test_packaging.py` (1.3.3 → 1.3.4 in the version, README and zip-name asserts)

- [ ] **Step 1:** Update the packaging test asserts to 1.3.4 and `WHAT'S NEW IN V1.3.4`; run → FAIL.
- [ ] **Step 2:** README section, plain words, no names: "- 15 new roasts: team kills, decoys, molotovs, tasers, no-scopes, ninja defuses and more. - Roasts no longer assume everyone is a he." Bump `APP_VERSION`.
- [ ] **Step 3:** `python -m pytest -q tests` → all pass; build with `python tools/build_zip.py` (or the packaging test's build path) and confirm the privacy scan reports zero findings.
- [ ] **Step 4: Commit** `build: v1.3.4`.
