# Fitbit sleep in the quiet-window chart: plan

Status 18.12.2026: **plan, for Thierry to review.** Nothing is built yet. This is step 4.1 of
[Wearables.md](Wearables.md) (section 6), after the comparison for the thesis (section 7, built in PR 82).

## What it adds

Right now a clinician sees Thierry's Fitbit only as one line in Settings ("Fitbit: connected since ..."). The nights
themselves are stored and used by the comparison, but no view draws them.

The idea: in "Devices quiet at night", each night gets a second, thin bar next to the quiet bar, from falling asleep
to waking up as the Fitbit measured it. Then you see at a glance how far "devices quiet" is from "asleep", night by
night. That gap is the most useful part for clinicians, and it also covers time to fall asleep and waking at night,
the sleep-protocol wish from the expert call.

```
        Mon     Tue     Wed
22:00   ▓       ▓
23:00   ▓ │     ▓       ▓
00:00   ▓ │     ▓ │     ▓ │      ▓ quiet window (as today, with the last-use line)
01:00   ▓ │     ▓ │     ▓ │      │ asleep (Fitbit), awake parts lighter
 ...
07:00   ▓       ▓ │     ▓ │
```

## What stays as it is

- The quiet window, its usual range, its flags and the last-use line don't change.
- No usual range and no flags for the Fitbit nights. They're only drawn next to the network's view.
- The scripted personas have no Fitbit, so their charts look the same as now.
- The assistant gets no Fitbit data (open question 3 in Wearables.md).

## How it would work

**Data.** The portal already has what it needs:
- `GET /api/profiles/{pid}/wearables/nights` returns the stored nights. It already checks who may see them
  (`wearables.may_see`) and answers 403 otherwise.
- Each night has the same time convention as the quiet window: the date the sleep ended on, and minutes from that
  midnight, negative for the evening before. So a Fitbit night and a quiet window of the same date line up without
  any conversion.
- There's one night per date: the one Google marks as main sleep, else the longest.

**Backend.** Almost nothing:
- The chart only needs the times, the awake parts and a few totals. The endpoint gets an optional `?fields=chart`
  that leaves out the raw stage list, the device name and Google's ids.
- It only returns nights that are real nights, by the same rule as the comparison (`wearable_compare.is_night`: at
  least 60 minutes between 00:00 and 06:00). A day sleep after a night out isn't drawn.
- Tests: the field filter, and that a parent without the person's OK still gets 403.

**Frontend** (`Overview.tsx`, `QuietWindows`):
- When the profile has a connected Fitbit and the viewer may see it, the chart loads the nights for the days it
  shows. A 403 or an error just means no Fitbit bar, never an error on the page.
- For each night with a Fitbit sleep, a thin bar (about a third of the quiet bar's width) right next to the quiet bar,
  from falling asleep to waking up. Awake parts of 5 minutes or more are drawn lighter inside it, so wakings at night
  sit right next to the "use at night" dots.
- Tooltip, below the network lines:
  - "asleep (Fitbit) 23:40 → 07:05, 6 h 50 asleep"
  - "awake 35 min, 4 times"
  - "fell asleep 25 min after the last use before the long quiet", only when that time exists
  - "sleep stages still being processed" while Google hasn't finished the night
- Key: "asleep (Fitbit)", only when there's at least one Fitbit night.
- The chart's caption gets one sentence: "asleep" is the Fitbit's estimate, not a sleep lab's.
- "About the data" gets a short paragraph on what the Fitbit adds and what it doesn't.
- Tests: bars only with nights, no bar and no error on 403, the tooltip lines, the key.

## Who sees it

The same rule as the nights endpoint, which is the person's own choice in My week:
- **the person:** always;
- **clinicians:** if the person allowed it ("My clinicians may see my Fitbit sleep", on by default);
- **parents:** only if the person allowed it ("My parents may see my Fitbit sleep", off by default).

The last-use line stays hidden from parents either way, as decided on PR 82.

## What Thierry should decide

1. **Bar next to the quiet bar** (as above), or the Fitbit sleep as an outline drawn over the quiet bar? Next to it is
   easier to read when the two overlap a lot, which they usually do. I'd go with next to it.
2. **Awake parts drawn lighter inside the bar:** yes or no? Yes shows the wakings, but makes the chart busier.
3. **Parents:** follow the person's checkbox, as above? Or keep the Fitbit away from parents in the chart for now,
   like the last-use line, even if the person ticked the box?
4. **The "fell asleep N min after the last use" line in the tooltip:** useful for clinicians, or too much like a
   measurement? The network can't tell a check after waking from the last use before sleep (PR 82).
5. **Nights where the gateway didn't record:** draw the Fitbit bar anyway (the Fitbit doesn't depend on the gateway)?
   I'd say yes, the quiet bar is simply missing on those nights.

## Effort and order

About a day: half a day for the chart, the rest for the endpoint filter, the texts and the tests. Then deploy to the
HP and check it in the browser on Thierry's nights (clinician login) and with a parent login that may not see them.
No screenshots of his nights go into the repo or the PR, since the repository is public.

It's a separate PR after PR 82 is merged.
