# Quiet window vs. falling asleep: options

Status 18.12.2026: **option A, built** (PR 82). Found by the Fitbit comparison
(`cmn_frontend/wearable_compare.py`, [Wearables.md](Wearables.md) section 7).

Built: `observed.quiet_window` also gives `last_use`, the start of the longest stretch inside the quiet window
without any use (short ones included); the same as "went quiet" when nothing was merged. The quiet-window chart
draws it as a dark line across the night's bar and names it in the tooltip ("last use before the long quiet"),
with a key entry. The person and professionals get it, parents not (`api.PARENT_HIDDEN_OBSERVED`). No usual
range and no flags: the quiet window, its ranges and its flags are unchanged. `wearable_compare` reports it
against the Fitbit's sleep onset ("last use vs fell asleep"). Its limit (Thierry on PR 82): it can also be a short check after waking in
the night (asleep at 23:00, a check at 02:50, the line at 02:55), and the network cannot tell the two apart. The
key's text says so; a clinician should not read the line as the time of falling asleep on its own.

## Thierry's answers (PR 82, 18.12.)

1. **Option A:** the quiet window stays as it is; the last use before the long quiet is added as a second time.
2. Shown **in the quiet-window chart itself and in its tooltip**. The person and clinicians see it, parents not yet.
3. The early wake times stay a **known limit**.
4. **Yes**, aggregated results from his Fitbit may be in this repository and in the thesis report, no single nights.
   They are recomputed first, after the two fixes of the comparison (complete nights only, night sleeps only) and
   once he has ticked the research box in My week; only the new numbers go into the report.

## The problem in one sentence

When someone uses the phone briefly several times after midnight before falling asleep, the portal ignores those
short uses, so the quiet window starts hours before the person actually fell asleep.

## Why it happens

The portal has a rule for a *phone check in the middle of the night*: a use of up to 15 minutes between 00:00 and
05:00 does not end the quiet window (`observed.quiet_window`, `BRIEF_USE_MIN`). The use is counted under "Use at
night" instead.

That rule cannot tell these two nights apart:

```
Night 1: awake in bed before sleeping        Night 2: asleep, wakes up and checks the phone
23:00  last use, devices quiet                23:00  last use, devices quiet, falls asleep
00:30  short use                              00:30  short use (woke up)
01:10  short use                              01:10  short use (woke up)
01:40  short use, then falls asleep           01:40  short use (woke up)
07:00  first use in the morning               07:00  first use in the morning
```

The network sees exactly the same traffic in both. Only the wearable knows that in night 1 the person was awake the
whole time until 01:40. In both cases the portal says "quiet from 23:00 to 07:00".

## What the Fitbit comparison showed

The results from Thierry's Fitbit are **not in this public file** until he agrees (question 4). They are on the
HP: `sudo docker exec cmn-portal-v3 python -m cmn_frontend.wearable_compare --profile thierry`. In short: the
quiet window often started well before the Fitbit's sleep onset, the same nights without the merging of short uses
did not, and the thesis metric **C4_F1** (onset, no merging) was close to the Fitbit.

## Why we cannot just change the rule

The merging exists for the scripted insomnia persona **Ben**. His script goes to bed (`bedtime_check`, e.g. 23:17)
and then has deliberate `night_bursts`: short phone uses 30-40 minutes apart (e.g. 01:33 and 02:08). That is
night 2 above, and to the network it looks exactly like night 1.

The most careful change we tried, merging short uses only when there are at least 60 minutes of quiet **on both
sides**, gives:

| Persona (scripted) | Nights | Quiet window changes on | Effect |
|---|---|---|---|
| Ben (insomnia) | 37 | 7 nights | onset 1.5-3 h later, e.g. 23:30 → 02:15 |
| Maria | 37 | 2 nights | onset later |
| Carl | 37 | 0 nights | - |

It also changes nights of the two real people on the gateway (most of Thierry's, few of Karla's).

Changing the quiet window also changes the usual ranges and flags built on it ("Shorter quiet window at night").
And the decision would rest on about two weeks of one person.

## The options

### A. Show a second time (recommended)

- The quiet window stays exactly as it is. It then means "went to bed, devices mostly quiet".
- Each night additionally gets **"last use before the long quiet"**: the start of the longest stretch without any
  use (essentially what C4_F1 measures). This is close to falling asleep.
- Tooltip, e.g.: "quiet from 23:00, last use 01:40".
- The Fitbit comparison reports both against the Fitbit.
- **Nothing else changes:** no flags, no usual ranges, no personas.
- For the thesis this is a finding in itself: the quiet window is closer to "went to bed" than to "fell asleep".

### B. Change the rule

- Merge short uses only when there are at least 60 minutes of quiet on both sides.
- Thierry's quiet window then starts at about the right time.
- Ben's quiet window gets 1.5-3 hours shorter on 7 nights, Maria's and Karla's shift slightly, and their flags
  change. One could argue that is more truthful for Ben (he is awake with his phone), but it changes how the
  insomnia persona looks in the demo.

### C. Change nothing, only document it

- The quiet window stays as it is, no second time.
- The thesis report says: the quiet window measures "went to bed"; for falling asleep use C4_F1.

## A separate, smaller issue: early wake times

On some nights the quiet window ended well before the Fitbit's wake time, because of a single short use early in
the morning after which the person slept on (an alarm or a quick check). Allowing the "phone check" merging until
07:00 would fix those nights. **Not recommended:** on mornings when someone leaves the house right after a
phone check (Ben's office days), there is no traffic afterwards, so the quiet window would then run until 14:00.
To be noted as a known limit.

## Questions for Thierry (answered above)

1. A, B or C?
2. If A: where should the second time show up? Only in the tooltip of the quiet-window chart, or also as its own
   row in "Day by day"? Should parents and the person see it, or only clinicians?
3. The early wake times: fine to leave as a known limit?
4. Is it OK that aggregated results from your Fitbit (totals, no single nights) appear in this
   public repository and in the thesis report?
