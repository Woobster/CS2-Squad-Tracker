# More roasts, gender-neutral wording — design (small change)

Extends `claude/design-v1.3-full.md`. Everything there still holds unless this changes it.

## Why

The friend groups have both men and women, so roasts must not say he/his/him. The owner also wants more variety in Roast of the night: 15 new roasts were drafted together and approved on 2026-12-05.

## Goals

1. Add 15 roasts (ids 21–35) to `roasts.json`, each with a Trash talk and a Friendly version.
2. Reword the 5 current roasts that use he/his/him (1, 3, 11, 14, 19) to be gender-neutral.
3. Every roast uses a stat the app already computes. No new stats.

## Non-goals

- Each person's own roast file (discussed 2026-11-25, parked).
- New awards, new stats, UI changes.

## Anti-goals

- Gendered words (he, his, him, she, her) in any roast text, Trash talk or Friendly.
- "1 teammates"-style grammar.
- A new roast firing on ordinary nights so often that it crowds out the others.

## Approaches

1. **Add the 15 the same way as the current 20** (JSON entry plus its case in `roasts._vars`). **Picked by the owner.**
2. Let `roasts.json` name the stat for each placeholder, so future roasts need no code. Not picked for now; it's the groundwork for the parked own-file idea.

## Design

### Reworded roasts (Trash talk)

- 1: {name} flashed their own team {n} times. At this point the other team is paying them.
- 3: {name} died with {n} grenades still in their pocket. Saving them for retirement.
- 11: {name} got {n} wallbang kills. Walls are scared. Enemies aren't.
- 14: {name} played {p} of {t} matches and still topped the K/D. Imagine if they'd stayed.
- 19: {name} hit {s}% of their shots. Stormtroopers are taking notes.

The Friendly versions of these are already neutral and stay as they are.

### New roasts

Triggers are over the session's event-file matches, like the existing ones. "Top" means highest among the ticked people (the existing `top` op, needs 2+ ticked).

| id | Trigger | Trash talk | Friendly |
|---|---|---|---|
| 21 | team_kills ≥ 1 | {name} killed {n} teammate{s}. Wrong team, right aim. | {name} took out {n} teammate{s}. Keeping everyone on their toes. |
| 22 | decoys thrown ≥ 3 | {name} threw {n} decoys. The enemy wasn't fooled. Neither were we. | {name} threw {n} decoys. A true believer in the art of deception. |
| 23 | molotovs thrown ≥ 10 | {name} threw {n} molotovs. Not a CS player, an arsonist. | {name} threw {n} molotovs. Keeping the whole map warm. |
| 24 | HEs + molotovs thrown ≥ 10, and utility damage per grenade ≤ 10 | {name} threw {n} HEs and molotovs for {dmg} damage. Fireworks, basically. | {name} threw {n} HEs and molotovs for {dmg} damage. Pretty, though. |
| 25 | average time alive ≤ 35 s (played ≥ half the matches) | {name} lived {s} seconds a round on average. Speedrun any%. | {name} lived {s} seconds a round on average. Always first to the action. |
| 26 | weapons dropped to enemies ≥ 3 | {name} armed the enemy {n} times. Charity starts at home. | {name} lent the enemy a gun {n} times. Generous to a fault. |
| 27 | taser buys ≥ 2, and Zeus kills = 0 | {name} bought {n} tasers and zapped nobody. | {name} bought {n} tasers. The big zap is coming, any day now. |
| 28 | kills while blind ≥ 2 | {name} got {n} kills while blind. Eyes are overrated. | {name} got {n} kills while blind. Who needs to see, anyway? |
| 29 | no-scope kills ≥ 1 | {name} hit a no-scope. We'll be hearing about this for a year. | {name} hit a no-scope. Absolute cinema. |
| 30 | ninja defuses ≥ 1 | {name} defused right under the enemy's nose. Rude. | {name} pulled off a ninja defuse. Sneaky and stylish. |
| 31 | closest kill ≤ 1.0 m | {name} got a kill from {m} m away. That's not a gunfight, that's a hug. | {name} got a kill from {m} m away. Up close and personal. |
| 32 | top deaths, and ≥ 19 deaths per match | {name} died {n} times. The death cam has a favourite. | {name} died {n} times. Spent a lot of time supporting from the sidelines. |
| 33 | rounds survived ≥ 8, and kills ≤ rounds survived | {name} survived {n} rounds with {k} kills. Alive, technically. | {name} survived {n} rounds with {k} kills. Safe and sound, every time. |
| 34 | flash assists ≥ 5 | {name} got {n} flash assists. Does the work, someone else gets the kill. | {name} got {n} flash assists. The unsung hero of the night. |
| 35 | bomb plants ≥ 8 | {name} planted {n} times. Bomb delivery, no tips. | {name} planted the bomb {n} times. Reliable delivery service. |

Notes:
- `{s}` in 21 is "" for 1 and "s" otherwise. `{m}` in 31 has 1 decimal.
- 24 uses the app's utility damage, which counts HE and fire damage together; that's why the line names both.
- 25, 32 and 33 need derived values (`avg_time_alive_s` is already a weighted session value; deaths per match; kills vs rounds survived). 24 needs HE + molotov count and damage per grenade. 31 needs the closest kill's metres. These are added in `awards.derive` or the roast code, not as new stats.
- Ranking and the "2 roasts, never the same person" rule are unchanged.

### Version

`APP_VERSION = "1.3.4"`, README "What's new" line.

## Calls I made (Claude), open to correction

- All trigger numbers above.
- The Friendly wordings and the reworded Trash talk lines.
- Version 1.3.4.

## Left to the builder

- Where the derived values live, and tests: each new roast fires on crafted totals and not below its trigger; no roast text (both levels) contains he/his/him/she/her as a word.
