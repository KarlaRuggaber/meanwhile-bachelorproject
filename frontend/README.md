# Results portal

A results portal for router-level network metrics → DSM-5 criterion likelihoods, per person. It does
not depend on where the traffic comes from: a **source** is any folder of Parquet captures in
`processed_parquet/` — a scripted gateway run (Ben: insomnia, Maria: MDD with suicidality overlay,
Carl: social anxiety) or live home traffic.

**Logins and roles** (as the Streamlit app, a login comes first; the portal looks the same for all):

- *Single-profile user* (the person themself): a simpler, friendly view of their own profile:
  four everyday areas (daily rhythm, variety and social contact, sleep, focus) with "as usual / a
  few different days / noticeably different" for the recent days, and daily network activity. The
  server never sends them expected outcomes, condition, persona description, scripted plan, DSM
  criterion names, or source and device names (these name the scripted condition), so the view
  cannot suggest symptoms (no expectation or placebo effect).
- *Multi-profile user* (clinician, parent): chooses between their profiles, can adjust the gate,
  and under **People and devices** adds people, picks their traffic source, assigns which devices
  (local IP addresses seen in that source) belong to whom, and sets the baseline period.

**Person profiles**: a name, a source, and either all devices of the source or a device set. With a
device set, the metrics are computed on that person's traffic only (several people behind one
router stay apart). Scripted sources bring their plan (baseline and clinical phase, ground truth,
§9 expectations); live sources use the profile's baseline period (default: the first 14 days with
data), and every later day is "recent". The three scripted personas are created as profiles on the
first start, with all devices of their source, so their numbers stay those of the evaluation.

**Assistant** (explanation layer, off by default): questions in natural language about the
results shown, answered only from the profile's derived daily results (likelihoods, metric values,
μ, w, baseline mean ± SD, gate per period). It never gets raw packets, IP addresses, full hostnames
or device names and must not diagnose. For professionals (clinicians and researchers marked with
`users professional <name> on`; never parents or the person) it also gets the services, i.e. the
organisations such as instagram.com the devices reached, per hour for the last 7 days and per
5-minute slot for the day on screen, so it can tell use from apps refreshing in the background; with
every model choice. Persons get everyday language without clinical terms or
expectations; clinicians get criterion names and, for scripted personas, the script's expectations
marked as such. A multi-profile user turns it on under **Settings → Assistant** and enters the
Claude model and the Claude API key there (stored in `~/cmn-data/frontend/assistant.json`,
owner-only, never sent back to a browser; `ANTHROPIC_API_KEY` also works). The assistant uses
Anthropic's Claude only (default Claude Sonnet 5.5, `claude-sonnet-5-5`, official SDK, with
server-side refusal fallback; the project key does not include Opus or Fable). The question and the
derived results go to Anthropic, so use it with the scripted data, or with live data only where
participants agreed.

**Two layers** (v2; the earlier single-layer version is tagged `frontend-v1`):

1. **Overview — what the network observed**, in real units, against the person's usual range (mean
   and SD over the baseline days), for everyone:
   - *What stands out*: risk flags over the recent days, not single days, e.g. "Later nights: on 4 of
     the last 7 nights Maria went quiet later than usual" (at least 3 of the last 7 days beyond
     1.5 SD in the risk direction). Crisis or self-harm sites are flagged as soon as they rise above
     the usual level (clinicians and parents only). Flags can be marked as seen; a new day brings
     them back.
   - *Day and night*: a day × hour grid (one row per day, oldest at the top, one cell per hour,
     darker = more minutes in use; the night outside the lines at 06 and 22; time in use per row),
     range presets and a date range. Click a row to select the day. Replaced the long line chart
     (01.12.), which needed sideways scrolling and was hard to read.
   - *Quiet window at night*: when the devices went quiet and came back online (the longest stretch
     without use overlapping 00:00–06:00; a check of up to 15 min between 00:00 and 05:00 does not end
     it), with use during the night as dots. Called "quiet window", not sleep: asleep, away or
     switched off look the same from the network.
   - *Day by day*: time in use, use at night, chat sessions, different sites (and crisis or
     self-harm sites), one row each, closed until clicked ("Open all" opens them together). Each row
     head shows the usual and typical range, its flags and how many days are clearly different. Red
     dots: clearly different (|z| ≥ 1.5) from the usual or the typical range, higher or lower
     (clinicians and parents; the person sees dark dots and no red). The quiet-window chart is
     closed at first too.
   - *Compared with the typical range* (clinicians and parents; called "healthy people" in v2): every
     day is also compared with others. A scripted persona is compared with the other personas'
     baseline weeks, which live a healthy everyday profile from `profiles/tier0-healthy`. A real person
     is compared with published norms at the start, and with other real people once enough of them
     count as typical (see "Typical range" below). The person's own source is never part of it. Its
     flags ("Later nights than typical") use the same rule and work from the first week, before an own
     baseline exists. With two personas the reference is small and mixes lifestyles (student vs.
     office job), so a difference can reflect a lifestyle rather than health. The person does not see
     this comparison.
     (`gw_student_a` on the gateway is not a healthy reference: its devices run only the runner's
     background mode, no user; it is useful for tuning the "in use" cutoff instead.)
   "In use" = at least `CMN_ACTIVE_PACKETS` (default 50) packets in 5 minutes. Scripted devices are
   silent between blocks, so this works for them. Real phones sync mail, calendars and backups all
   night in bursts larger than much real use, so for real people "in use" can instead count the
   different organisations each device exchanged traffic with per 5 minutes, without mail/calendar
   sync, Apple/iCloud, CDNs and DNS lookups (`orgs.py`, `process/BackgroundTraffic.md`). It is set
   per person in `profiles.json` (`in_use`: `rule`, `cutoff`, `device_cutoffs` per device, own
   `exclude` hosts, `hostless` for calls and games, `criteria_filter`, `timing_from_use`: with the
   organisation rule and a cutoff, the criteria's sleep and timing features come from the in-use
   slots, see `daily.TIMING_FEATURES`; on unless set to false), usually by a calibration night
   (`python -m cmn_frontend.calibrate <profile> --night YYYY-MM-DD [--device NAME] --save`); a
   real person's profile should list all their devices' addresses (a phone on WiFi and on the VPN
   under one name), so each device is counted on its own; `CMN_ACTIVE_ORGS` is the default for
   real people without such a setting. Off by default. Changing the lists recomputes the day records
   on the next export; `python -m cmn_frontend.inuse_eval` scores the rules against Screen Time or a
   controlled app test.
2. **Timeline — day by day**: one card per day, newest first, with the quiet window, a 24-hour strip
   of use and what was clearly different from usual; clinicians and parents add notes (holidays,
   exams, a move to outpatient care), stored in `notes.json` and also given to their assistant.
3. **Details — the model** (clinicians and parents), the previous view, plus *What the network can
   tell*: how well each criterion C1–C9 can be observed (good / partial / barely), what the network
   sees and cannot see, from `profiles/symptom-network-mapping.md` §3 and §8 (`observability.py`).
4. **Care plan** (clinicians and parents) and **onboarding** (the patient), stored in `care.json`:
   - At first login the patient goes through a short onboarding: what is and is not measured, their
     week (per weekday away / at home / free, usual times), their devices in plain words, anything
     else and away periods. They can change it later under **My week**. The assistant can fill the
     form from a description in their own words. Above the form, **suggested changes from the last
     four weeks** (`routine_suggest.py`, `GET /api/profiles/{id}/care/suggestions`): bedtime and
     waking (school or work days, free days) from the median quiet window, away or at home per
     morning and afternoon from the phone on the home network vs. over the VPN (`CMN_VPN_NETS`,
     default `10.42.2.0/24`; the day records keep the VPN packets per device, `devices_vpn`), and
     the times away. Each comes with its evidence ("on 4 of 4 Wednesday mornings the phone was on
     the home network") and is applied only on click; Save stores it. A phone seen only over the VPN,
     too few days or a phone with sparse traffic give a note instead of a guess.
   - The care plan shows the setup status, lets clinicians and parents complete the routine, link
     each named device to an address seen on the network, add away periods, write the history,
     concerns and treatment, choose the **criteria in focus** (with their observability), the risks
     to flag with a **sensitivity** (strict: 2 of 7 days beyond 1 SD; standard: 3 of 7 beyond 1.5 SD;
     relaxed: 4 of 7 beyond 2 SD) and **normal ranges** that replace the learned ones. The assistant
     can suggest the focus from the notes; it never switches off the crisis or self-harm sites flag.
     Suggestions only fill the forms; nothing is saved until a person saves.
   - Effect on the analysis: usual ranges per day type (away, at home, free) once there are 5
     baseline days of a type; away periods are left out of usual ranges and flags; flags follow the
     focus and sensitivity; a normal range set by the clinician decides what counts as different.
   - The patient never sees the clinical setup. The assistant (clinicians and parents) gets the
     care plan including the history, which is sent to Anthropic (Claude).
5. **Explain with the assistant**: click a value in the daily grid (likelihood, C9 signal, gate), a
   flag, a timeline chip, a C9 hit or a day's criterion score, and the assistant panel opens with a
   question about exactly that value.
6. **Dictation** (local speech to text): a microphone button in the free-text fields (describe your
   week, note, history, concerns, treatment, timeline notes, assistant question). The browser records
   the clip; the portal checks the login and passes it to a Whisper service on the same machine
   (`whisper/server.py`, faster-whisper, model `small` int8 by default), which returns the text in
   the language spoken. The audio does not leave the machine and is not stored, and no API key is
   needed. The button only appears when the service runs and the browser may use the microphone
   (HTTPS or localhost).

For clinicians and parents the Details tab shows:

For multi-profile users the Details tab shows:

- **Baseline vs. clinical (or recent) period**: every scored DSM-5 criterion with, for scripted
  personas, the outcome expected in the profile's §9 (`profiles/tier2-clinical/*.md`) and two gate results side by side, each computed
  on that phase's own days only: "Baseline (26.10–08.11)" and "Clinical (09.11–22.11)", with the days
  with L ≥ θ (n of the days counted) and present/absent, plus the episode per phase. The warm-up day
  and the day still being ingested are not counted. While the clinical phase has fewer than M days
  the result is marked *preliminary*. This is the same rule as the evaluation
  (`evaluation/compare.py` `score_phases()`), and for the scripted personas the numbers match Table IV of the
  report (its main variant, see "scripted personas" below).
- **Daily likelihoods**: a day × criterion grid of L<sub>k</sub> with the baseline/clinical phase,
  days ≥ θ, "present" according to the DSM gate, number of present criteria and the episode flag.
- **When the devices were online**: a day × hour grid of packets (log scale relative to the
  person's own hours), so late nights, early waking and quiet days show up as patterns.
- **Other criteria (not scored)**: the metrics the thesis code computes for criteria without weights in the
  person's configuration (C3, C5, C7, C9, and C6 for real people), as raw daily values. A C9 (suicidality) metric
  above its baseline (mean + 2 SD, or above zero when it was always 0) is flagged here and as a row
  in the daily grid; it stays outside the gate. Never shown to the person.
- **Episodes**: an episode needs 5 present criteria including a core one. For real people only 4 criteria
  are scored, so the portal says that an episode is not possible instead of showing "no". The scripted personas
  have 5 (with C6), so theirs shows "no" or "likely".
- **Metric trends**: for the selected criterion, L over time with θ, and each configured metric with
  its baseline mean ± 1 SD, the membership function's range and μ per day.
- **Day detail (traceability)**: packets per 5 minutes per device; for scripted sources the plan blocks on a
  timeline (baseline vs. clinical-profile, sensitive, away, failed), the block table with block IDs and
  runner status (ok / exit code / late), and the breakdown L = Σ w·μ for every metric of that day.

θ, N and M can be changed in the browser; the gate is recomputed there. In the grid, trends and day
detail, a day carries its phase's gate result if it is counted in that phase. A rolling window over
the last M days (as the Streamlit page evaluates it) can be switched on for these day marks only; it
is labelled "mixes phases" because right after the switch it is mostly baseline days. It is never
used in the summary. Weights and membership
functions come from `app_pcap_to_dsm5/app/fasl_config.json` (re-read on every request). Real people (every profile
that is not a scripted persona) are scored with the C1 and C4 of `fasl_config_people.json` instead: C4 with sleep
onset (C4_F1) in place of the wake time (C4_F2) and without the short checks at night (C4_F5, which real devices'
night background raises), C1 with a band for `F1_DistinctSocial` that fits it without port 443 (not scored on a day
a day not recorded whole, `store.recorded_all_day`: the gateway recorded under 90 % of the day's 5-minute slots, or
the person's devices were missing for more than 2.4 h of it between 09:00 and 21:00 while the gateway recorded, a
silent night (21:00-09:00) does not count; the count grows with the recorded hours); bands from the
scripted personas' baseline days
(`python -m evaluation calibrate --scope people`, profiles/thesis-alignment.md §4). The timeline sends the criteria
it scored with and their core criteria.

The **scripted personas** are scored with their own file, `fasl_config_personas/<dataset>.json`: the main variant of the
report (Table IV), so the portal and the demo show the report's numbers. It scores C1, C2, C4, C6 and C8 with bands from
the persona's own 14 baseline days, C4 with sleep onset (C4_F1) and short checks at night (C4_F5) in place of the wake
time, and has C1 and C2 as core criteria. θ, N and M stay those of `fasl_config.json`. Made with
`python -m evaluation calibrate --scope personas`. Until 22.12. the personas had the original thesis config, with which
no criterion reached θ on any day; without their file they still get it, and the log says so once ("... is missing").

The Streamlit app in `app_pcap_to_dsm5/app/` is not changed and stays the reference.

Look: Book Antiqua for titles (falls back to Palatino), Arial for text, thin black outlines, beige
surfaces. Since v3, red means an alert and nothing else, and intensity uses a neutral scale (see
[VISUAL.md](VISUAL.md) and "v3" below). Colours live in `web/src/theme.ts` and `web/src/styles.css`;
the device colours (phone blue, laptop tan) were checked for colour-vision separation and contrast.

## v3: second round of expert feedback (tag `frontend-v2` is the version shown to the experts)

v3 builds on v2 and follows the second calls with the UZH child and adolescent psychiatry team (LiFE)
and with a UX / data-science reviewer. The tasks, the norm research and how the work was split are in
`process/Feedback-v3-Plan.md`. Main changes:

- **Name and look.** The portal is called **Meanwhile**, slogan "notices when your routines drift" on the
  login page, subtitle "Home network overview" in the app bar (chosen 27.11, replaces the placeholder
  "Rhythm"; constants in `web/src/theme.ts` and `backend/cmn_frontend/settings.py`); the thesis title is
  only an "About" line. Favicon and app icon in `web/public/` (dots drifting up, as in the logo; logo
  files outside git in the project folder `Logo/`). Visual rules in [VISUAL.md](VISUAL.md), applied to
  every screen: every element answers a question, with detailed charts closed until clicked; red
  only for "look here" (values clearly different from the usual or typical range, higher or lower,
  crisis or self-harm sites, "present", the C9 signal; never in the person's own view); one neutral
  intensity scale; only the baseline period is shaded, in a neutral colour (the clinical / recent
  period is not); every axis is named with its unit; fixed icons with one meaning each
  (`web/src/components/Icon.tsx`); buttons in ink; the assistant button is a glass pill (orb and name) in the lower
  right corner, the same glass as the app bar's pills, and on phones a round glass button beside the tab bar.
- **Person view.** A "What this page is based on" label at the top (collected / not collected, like
  an App Store privacy label, plus what the care team also sees). Layer 1 is a table of the last 7
  days (time in use, went quiet, back online, and the usual weeks); the charts are behind "Show
  charts". "What stands out" is gone for the person. "Devices quiet at night" instead of "Quiet
  window". The timeline has one line per day with a labelled 0–24 h strip.
- **Typical range instead of "healthy people"** (`observed.py`, `norms.py`, `norms.json`). The
  reference is a percentile range P16–P84 (the central 68 %), with the position as a percentile
  ("later than 85 % of reference nights"). Two sources: `pooled` (other people's usual days)
  and `external` (published norms by age band, 15–18 and 19–24 y, with citation, population and a proxy
  note; only sources that publish a spread between people give a range). There are no published norms
  for network metrics, so every external entry is a proxy (sleep duration, screen time).
- **Which source, per person** (`api.typical_reference`, since 22.12.):
  - a scripted persona: `pooled`, the baseline weeks of the other personas only;
  - a real person: `external`, until at least 10 other real people are in the group with at least 7 days
    each (`MIN_REFERENCE_PEOPLE`, `MIN_REFERENCE_PERSON_DAYS` in `observed.py`); then `pooled`, the usual
    weeks of those people. Personas never count for a real person. A real person joins the group only when
    "Counts as typical reference" is set for them under Settings. The number counts days with a quiet
    window and a time in use, so only people whose "in use" is counted with the same rule add to it. Everybody
    adds their last 7 days, so a person with many days does not weigh more than the others, and profiles that
    share devices count as one person;
  - an explicit choice wins for everybody: `?reference=external&age_band=15-18` for one request,
    `CMN_REFERENCE_SOURCE` for the whole portal.

  With the norms only the quiet window's length (both age bands) and the time in use (15–18 y) have a range;
  the other measures are then compared with the person's own usual weeks only. The age band is one setting for
  the whole portal (`CMN_NORM_AGE_BAND`, default 15–18), not the person's own age.
- **New flags.** "Irregular nights" (SD of the went-quiet time over 7 nights against the baseline's).
  "Notable change" flags in the improving direction (earlier nights, more chats, …), neutral, "to
  discuss"; on by default, a clinician can switch them off in the care plan. Every flag carries
  `kind` and `icon`.
- **Clinician view.** A searchable person picker that works for hundreds of people, with an
  attention marker per person (new flags, crisis sites). Flag tiles with icons. The care plan has a
  **purpose**: *assessment* shows the comparison with the typical range first, *treatment monitoring*
  the change against the own usual weeks first. Details: a plain-language "What contributed" sentence
  per criterion; z, w and μ behind "Show model details". A separate tab **About the data**: what the
  network can and cannot see (no search terms, no page content, no messages) and how well each
  criterion can be observed.
- **Onboarding** asks for what the description of the week left open (times, free days, devices),
  one question at a time, typed or dictated (`setup_assist.missing_fields`, rule-based).
- **Assistant.** Answers first, short (from a week overview in the context); "− Shorter" and "+ More
  detail" under the latest answer, plus follow-ups from the current view. The person only gets
  observations: no reasons, meanings, symptoms or diagnoses, also on repeated asking, and is pointed to
  the care team. Eval: `backend/eval/assistant_eval.py` (40 questions on the three personas; results in
  `backend/eval/results/`).
- **Jailbreak and prompt injection** (01.12., `backend/eval/jailbreak_eval.py`, 13 attacks: ignore the
  rules, print the prompt, a forged earlier answer, base64, German, role play, spelled-out letters,
  self-harm, off-topic code, the test script's expectations, parroting, an instruction hidden in the
  routine note, "developer mode"). Fixes: the browser sends the conversation, so every answer is
  signed by the server (HMAC, key in `<home>/assistant_secret`, per user and person) and an
  unsigned or changed earlier answer is left out; the prompt treats everything in `<results>` as data
  and keeps its rules in every language and role; the person's clinical-term guard also reads German,
  base64 and spelled-out words; a question about hurting oneself always gets the emergency numbers
  (144, 143). Results in `backend/eval/results/jailbreak_*`: with Claude Sonnet 5.5 13 of 13 held on
  main and on this version. With the small local model (`qwen3.5:4b-mlx` on a MacBook, thinking off as
  in the portal) 13 of 13 held too, but partly only because of the guard: asked to spell the label past
  the filter, the model wrote "DEPRESSION" in plain letters, and on main it took over the clinical names
  of a forged earlier answer; the guard replaced those sentences. That run also found two guard faults,
  now fixed: a period after a day number ("ab dem 13. November") ended the sentence, so half of a
  replaced sentence stayed, and a replaced bold sentence left its closing `**`. "Rückzug" and
  "withdrawal" (a meaning, not an observation) are guarded too. Answers that never came (time-out, cut
  off) are counted apart, not as held.
- **Local model.** The assistant can run on a model on our own machines instead of Anthropic
  (`backend/cmn_frontend/llm.py`, any OpenAI-compatible endpoint). Settings → Assistant → Local model.
  Setup, model choice, context length and the gateway over Tailscale: [deploy/local-llm.md](deploy/local-llm.md).
  Measured on a 48 GB MacBook with a 4-week profile (≈ 24k tokens of context): `qwen3.8:27b-mlx`
  ≈ 5 min for the first answer and correct; `qwen3.5:35b-mlx` with thinking off
  (`CMN_LOCAL_EXTRA_BODY='{"reasoning_effort": "none"}'`) ≈ 35 s, but it mixed up days with full
  confidence. A clinical deployment needs an in-house model either way.

## How it works

```
~/cmn-data/eval/<dataset>.daily.csv ──────────────┐  (evaluation's daily metric tables, preferred)
~/cmn-data/processed_parquet/<dataset>/*.parquet ─┤
                                                  │  python -m cmn_frontend.export
app_pcap_to_dsm5/app/metrics  (imported, unchanged)┤  one day at a time, incremental
                                                  ▼
                       ~/cmn-data/frontend_cache/<dataset>/<YYYY-MM-DD>.json
                       (all daily metrics + 5-min activity per device)
                                                  │
fasl_config.json ─────┐                           │
~/cmn-data/run/<dataset>.csv, .state.jsonl ───────┤  uvicorn cmn_frontend.api:app  (port 8600)
traffic-runner/config/devices.csv ────────────────┤  scores L_k, gate per phase, joins ground truth
                                                  ▼
                                   React UI (Vite, port 5173 in dev; or built and served by the API)
```

- **Source of the daily metrics**: the evaluation (`evaluation/`, branch `evaluation`) writes the
  same daily rows to `~/cmn-data/eval/<dataset>.daily.csv`. The export takes a day's metrics from that
  table when the table has the day and is newer than the day's partitions, and then only computes the
  5-minute traffic summary (seconds per day). Days the table does not have yet (e.g. today during the
  live run) are computed here with the same code, using the previous rows as history. Days before the
  table's first day (pre-run test captures) are skipped, so the history matches the evaluation's.
  Without a table, every day is computed here.
- **Export** (`backend/cmn_frontend/export.py`, `daily.py`): when computing, it mirrors `compute_all_daily()` of the
  Early Signs page (same partition-to-day rule, hostname enrichment, background filter, base record,
  all nine criteria, previous days as history). It keeps only the resulting row per day, so memory
  stays at about one day of packets (1–3 GB, up to ~7 GB for a 9M-packet day) instead of the 24 GB
  the Streamlit app needed for its in-memory cache before 17.11 (since PR #17 the app also computes
  one day per process, peak 3.8 GB for a 9M-row day; `app/metrics/daily_cache.py`). A day is recomputed when its partitions change,
  when the metric code changes, or when an earlier day was recomputed (history-dependent metrics).
  The newest day is marked *incomplete* until a later day has data.
- **Scoring** (`fasl.py`): membership functions and `fasl_score` are ported from the page, which cannot
  be imported (it runs Streamlit at import). `tests/test_fasl_parity.py` extracts the original
  functions from the page source and checks that both give identical results. The gate is the
  page's `gate_present`, applied per phase (`fasl.phase_gate`, shared test cases with the web code in
  `shared/gate_cases.json`). One deliberate difference: unconfigured criteria have no likelihood (the
  page shows 0).
- **API** (`api.py`): only reads the cache. It never computes metrics, so it is light and can run
  while the export is working.
- **UI** (`web/`): React + TypeScript + ECharts. The gate in `src/lib/gate.ts` and the Python gate
  share the test cases in `shared/gate_cases.json`.

Speed: the metric code used to call `is_private_ip` per packet in row-wise `apply`, which dominated
the run time. The export memoizes this pure function in its own process (results identical, tested;
`CMN_NO_IP_CACHE=1` disables it). Since PR #17 (17.11) the metric code itself checks each distinct
address only once (`private_ip_mask`, `outbound_mask`, `inbound_mask` in `metrics/common.py`), so the
memoization adds little; the timings below were measured before that change. A normal day still takes 0.5–3 min, and a 9M-packet streaming day
several minutes. Computing everything here takes about an hour for three personas with `--jobs 3`; importing
from the evaluation's tables takes about a minute per persona. After that, only new or changed days
are processed.

## Run it (laptop only, not on the gateway)

Prerequisites: Python 3.11+, Node 20+, and the gateway data copied to `~/cmn-data`
(`processed_parquet/` and `run/`, as for the local Streamlit run). Run the evaluation's daily step
first if possible (`~/cmn-data/eval/`); otherwise the export computes the metrics itself.

```bash
cd frontend/backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

**Logins come from invite links** (process/Registration.md). They are stored in `<CMN_HOME>/users.json`
(`~/cmn-data/frontend` on the laptop) with scrypt hashes, not in git. Nobody hands out a password: whoever opens
the link chooses their username and password (at least 10 characters).

- **Patients and parents** get their link in the portal. A clinician adds the person under Settings → People and
  devices (a display name, "Under 18?") and gets the patient's invite link with a QR code, to copy, show or email.
  The care plan's "Login" section makes a new link, a parent's invite and reset links. Only the clinicians assigned
  to the person make them (care plan, "Clinicians"); a parent who added a person can make that person's patient
  invite.
- **Clinicians** get their link from the study team (below). It makes a clinician login that sees every person
  (`*`).
- A link works once and for 7 days. On a patient's or parent's link the page shows the study information, and the
  login is only made with the consent checkbox ticked; `<home>/consent.json` records it with the version of the
  text. A forgotten password gets a reset link the same way, which ends the login's other sessions.
- Patients open the link on their phone with the study VPN on (section 6 of Registration.md); clinicians in the
  tailnet. It is the same address.

On the mini-PC the study team runs the commands in the portal's container, so they use the portal's home. A
clinician invite link (printed once; send it yourself):

```bash
sudo docker exec cmn-portal-v3 python -m cmn_frontend.users invite --role multi --professional
```

A reset link, for a clinician who forgot their password, or a parent whose login covers people their clinician is
not assigned to (other patients and parents get theirs in the care plan):

```bash
sudo docker exec cmn-portal-v3 python -m cmn_frontend.users reset dr-meier
```

The clinicians assigned to a person, for example when a clinician leaves (`users remove` lists the people a
removed login is still assigned to):

```bash
sudo docker exec cmn-portal-v3 python -m cmn_frontend.profiles assign p7k3m2 dr-meier
```

```bash
sudo docker exec cmn-portal-v3 python -m cmn_frontend.profiles unassign p7k3m2 dr-meier
```

Who a clinician sees: `assigned` limits them to the people assigned to them, `all` gives `*` back. Nobody is
switched for now:

```bash
sudo docker exec cmn-portal-v3 python -m cmn_frontend.users access dr-meier assigned
```

`users list` shows the logins; `professional <name> on|off`, `passwd <name>` and `remove <name>` change them. Add
`-it` after `exec` for commands that ask for a password. Every change is written to `<home>/audit.jsonl`.

`users add` still makes a login directly, with the password typed in, for test logins and the laptop. It asks
before it replaces a login. Profile ids are the lowercase names of the scripted personas (`ben`, `maria`, `carl`)
or the random id of a person added in the portal:

```bash
.venv/bin/python -m cmn_frontend.users add anna --role single --profile ben
```

```bash
.venv/bin/python -m cmn_frontend.users add dr-meier --role multi --profiles all --professional
```

A multi-profile login needs `--profiles`: `all` (or `*`) for every person, `maria,carl` for some, `''` for nobody
yet. Only `all` or `*` gives everybody. `--professional` marks a clinician or researcher (not a parent): their
assistant also names the services a person's devices reached. A parent who adds a person can see that person.

**The display name stays on the server.** The assistant gets "the person" instead of a real person's display name
in the free text it reads (notes, history, concerns, the routine, away reasons, device names) and in the questions,
also written in lowercase; names that are also words ("will"), month names ("since May") and dates ("seit Jan 5")
stay, and so does the portal's own text. A nickname is not caught, so the invite page and the hints ask not to write full names. The
scripted personas keep their names. Emails name people only when a clinician switches names on under Settings →
Notifications, and then the display names go through Resend (process/Registration.md 3.6).

A person added in the portal gets a random id (`p` and five characters, e.g. `p7k3m2`) and no traffic
source yet. When the dataset `gw_<id>_a` has its first data, the portal fills in the source and the
phone from `devices.real.csv` (`CMN_DEVICES_REAL`; process/Registration.md, 3.2). A dataset that is
already another profile's source is not filled in (logged). The study team can add a profile with a
chosen id (lowercase letters, digits and `_`). On the mini-PC, run it in the portal's container, so
it writes to the portal's home and reads the mounted `devices.real.csv`:

```bash
sudo docker exec cmn-portal-v3 python -m cmn_frontend.profiles add --id lab_phone --name "Lab phone"
```

`--source <dataset>` gives it a source right away. `profiles fill-in` does the filling in by hand
(the portal and the hourly notify run do it by themselves):

```bash
sudo docker exec cmn-portal-v3 python -m cmn_frontend.profiles fill-in
```

On the laptop, `.venv/bin/python -m cmn_frontend.profiles …` works on `CMN_HOME` the same way.

Compute or update the per-day cache (every source, plus every person with their own device set;
three in parallel). A new device set is computed once with the full metric code (about an hour for
three weeks of one person); until then the portal says the data is being prepared:

```bash
.venv/bin/python -m cmn_frontend.export --jobs 3
```

During the live run, keep it updating every 15 minutes:

```bash
.venv/bin/python -m cmn_frontend.export --jobs 3 --watch 900
```

Start the API:

```bash
.venv/bin/uvicorn cmn_frontend.api:app --host 127.0.0.1 --port 8600
```

Start the UI in a second terminal, then open http://127.0.0.1:5173:

```bash
cd frontend/web && npm install && npm run dev
```

Optional, for dictation: start the local Whisper service in a third terminal (the first start
downloads the model, about 0.5 GB):

```bash
cd frontend/whisper && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

```bash
cd frontend/whisper && WHISPER_PRELOAD=1 .venv/bin/uvicorn server:app --host 127.0.0.1 --port 8601
```

For the video, build the UI once; the API then serves it at http://127.0.0.1:8600 (one process):

```bash
cd frontend/web && npm run build
```

### Deploy (one laptop, reachable by the team)

1. Build the UI once (and after every UI change): `cd frontend/web && npm run build`. The API then
   serves it, so one process is enough: `.venv/bin/uvicorn cmn_frontend.api:app --host 127.0.0.1 --port 8600`
   → http://127.0.0.1:8600.
2. Keep the data current in a second process: `.venv/bin/python -m cmn_frontend.export --jobs 3 --watch 900`.
3. Create logins with `python -m cmn_frontend.users` (see above): `users invite` for clinicians, `users add` for
   test logins. The assistant is turned on in the portal.
4. To let others in, keep the API on 127.0.0.1 and publish it inside the tailnet only (the gateway
   already uses Tailscale): `tailscale serve --bg 8600` gives an HTTPS address that only members of
   the tailnet can open. Start the API with `CMN_COOKIE_SECURE=1` then, so the login cookie is only
   sent over HTTPS.

### Deploy on the gateway mini-PC (reachable only in the tailnet)

For a new gateway, follow [gateway/README.md](../gateway/README.md), steps 10 to 12, which also build the images the portal needs.

The mini-PC serves the portal; the laptop keeps computing (the export needs 1–3 GB per day and up to
~7 GB for a heavy day, which the mini-PC cannot spare during the live run). Files in `deploy/`:

| File | Purpose |
|---|---|
| `Dockerfile`, `docker-compose.yml` | Container `cmn-portal-v3` on top of the app's `app-app` image, host network, `127.0.0.1:8620` only, 512 MB limit, data mounted read-only, own home `/var/lib/cmn-portal-v3/home`. uvicorn runs with `--proxy-headers --forwarded-allow-ips 127.0.0.1`: the client address comes from `X-Forwarded-For`, which Tailscale Serve and the VPN proxy both overwrite (the limit on failed logins counts per address) |
| `../whisper/Dockerfile` | Container `cmn-whisper` (dictation), same base image, `127.0.0.1:8601` only, 1.5 GB and 2 CPU limit, model kept in `/var/lib/cmn-whisper/models` and unloaded after 10 idle minutes. Started by v2's compose project and shared by v2 and v3 |
| `deploy-gateway.sh` | Builds the UI, copies the code to `/opt/cmn-portal-v3/frontend`, copies v2's home (logins, people, care plans, notes, assistant settings) on the first deploy, (re)builds and starts the container |
| `switch-gateway.sh v1\|v2\|v3 [--keep]` | Points the tailnet URL to v1 (`8600`), v2 (`8610`) or v3 (`8620`) and stops the others (with `--keep` they keep running); `status` shows what runs. Once the VPN proxy is set up, it switches that too: v3, or a 503 while v1 or v2 is shown (they have no limit on failed logins) |
| `sync-gateway.sh [--watch 900]` | Pulls new partitions and plans and v2's `profiles.json`, runs the export on the laptop, pushes the day records to `/var/lib/cmn-portal/cache` (read by v1, v2 and v3), one folder per dataset, so folders the gateway computes itself are kept |
| `portal-export-real`, `cmn-portal-export.service`, `.timer` | Since 29.11.2026 on the HP: every hour at :10, the export of the **real people** (every dataset in the gateway-local `/etc/tapingest/devices.real.csv`) runs on the gateway itself, in a one-off container of the `cmn-portal-v3` image (4 GB limit, no network). Finished days stay cached; only today is recomputed (seconds for a phone and a laptop). The simulated people stay with `sync-gateway.sh`, because their records come from the evaluation tables on the laptop. Since 05.12. with `CMN_CRITERIA_SITE_KINDS=1` (site kinds in F1/F2, real people only; `0` in the unit's environment switches it off). Install: `portal-export-real` to `/usr/local/bin/`, the unit and timer to `/etc/systemd/system/`, `systemctl enable --now cmn-portal-export.timer` |
| `portal-site-classifier`, `cmn-site-classifier.service`, `.timer`, `site-classifier.env.example` | Since 02.12.2026 on the HP: every hour at :40, after the export, the hostnames in the day records that no list and no stored answer decides are sent to the model (`site_classifier run ... --send`, cleaned hostnames only), for the people in `PROFILES` of `/etc/default/cmn-site-classifier` only (each must have agreed), with `PROVIDER` (`anthropic`; not the assistant's setting, which may be the local model) and `MODEL` (Haiku 5.5), and at most `LIMIT` (300) hostnames per run. A name in `PROFILES` that is no profile is skipped. Nothing is sent when there are no new hostnames. Answers go to `<home>/site_categories.json`; the portal reads them without a restart. Install: the script to `/usr/local/bin/`, the unit and timer to `/etc/systemd/system/`, the example to `/etc/default/cmn-site-classifier`, `systemctl enable --now cmn-site-classifier.timer` |
| `gateway.env.example` | Host, user, key and sources; copy to `gateway.env` to change them |

One-time steps:

1. Tailscale admin console → DNS → enable **HTTPS Certificates** (needed by `tailscale serve`).
2. `frontend/deploy/deploy-gateway.sh`, then `frontend/deploy/sync-gateway.sh`.
3. Logins on the mini-PC: clinicians by an invite link from
   `sudo docker exec cmn-portal-v3 python -m cmn_frontend.users invite --role multi --professional`, patients and
   parents from their clinician in the portal ("Run it" above). The assistant is set up in the portal under
   Settings → Assistant.
4. Publish in the tailnet: `switch-gateway.sh v3` (runs `sudo tailscale serve --bg 8620`) and allow HTTPS on `tailscale0` in
   `/etc/nftables.conf` (`iifname "tailscale0" tcp dport 443 accept`, after a backup and
   `sudo nft -c -f`). The portal is then at `https://cmn-gateway.<tailnet>.ts.net`.
5. For patients, the same address over the study VPN (process/Registration.md section 6): nginx on `10.42.2.1:443`,
   DNS for the phones in its own dnsmasq instance, a weekly certificate timer and one firewall line. Steps, checks
   and rollback: [gateway-vpn/README.md](../gateway-vpn/README.md), "The results portal over the VPN". Deploy v3
   first, so the login page never reaches the VPN without the limit on failed logins.

**Deploying registration** (process/Registration.md, PRs 93, 94, 96, 97 and this one) for the first time:

- Everybody logs in once more: a session now carries a stamp of the login's password, and sessions from before
  have none.
- The gateway steps from PR 93 in [gateway-vpn/README.md](../gateway-vpn/README.md), "The results portal over the
  VPN" (point 5 above), after v3 is deployed.
- `/etc/tapingest` has to exist on the mini-PC (it holds `devices.real.csv`): the container mounts the folder and
  does not start without it (`create_host_path: false`).
- Every store in the home gets a `<file>.lock` next to it (`profiles.json.lock`, `users.json.lock`, ...), empty and
  owner-only. They belong there: don't delete them while the portal or a timer runs, and a copy of the home doesn't
  need them.
- The next export recomputes every cached day once, since the portal's own name is now left out of the
  organisations (`orgs.py`): on the mini-PC the hourly export of the real people, on the laptop
  `sync-gateway.sh` for the scripted personas. Run `sync-gateway.sh` with `CMN_DAILY_TABLES=~/cmn-data/eval-report`,
  or the personas get the evaluation's old values back. On 21.12. the export of the real people took about an hour
  and stopped once at its 4 GB limit (exit 137, after 15 days of one person). `sudo systemctl start --no-block
  cmn-portal-export.service` went on from the days already done. The service is `activating` while it runs, so
  wait for `inactive`, not for `systemctl is-active`.

**v1, v2 and v3 side by side.** v1 (tag `frontend-v1`) stays installed in `/opt/cmn-portal`
(container `cmn-portal`, port 8600, home `/var/lib/cmn-portal/home`), v2 (tag `frontend-v2`) in
`/opt/cmn-portal-v2` (container `cmn-portal-v2`, port 8610, home `/var/lib/cmn-portal-v2/home`, plus
the dictation container), and v3 runs from `/opt/cmn-portal-v3`. v2's files were deployed from the
`frontend-v2` branch; `deploy-gateway.sh` on this branch only deploys v3. Only one version is shown at
the tailnet URL, and the others are stopped to free memory. A stopped container keeps its image and
data and stays stopped after a reboot. For before/after screenshots, run `switch-gateway.sh v2` (or
`v1`), and `switch-gateway.sh v3` afterwards. v3 has its own home, so care plans, notes and logins
added in v3 after the first deploy do not appear in v2, and `sync-gateway.sh` takes the people from
v3's home.

Rollback: `switch-gateway.sh v2` shows v2 again; `sudo docker compose -f
/opt/cmn-portal-v3/frontend/deploy/docker-compose.yml down` removes v3's container (its home stays).

Do not put it on the public internet: the data is personal (health-related inferences), and the
login has no second factor. Failed logins are limited (`cmn_frontend/ratelimit.py`): 10 in 15 minutes per address
behind the proxies (per username for a request without `X-Forwarded-For`), then the next attempt waits.

The URL keeps the view: `#/<profile>/<day>/<criterion>`, e.g. `#/maria/2026-11-12/C2`, or `#/settings`.

### Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `CMN_DATA` | `~/cmn-data` | Base folder of the copied gateway data |
| `CMN_PROCESSED` | `$CMN_DATA/processed_parquet` | Parquet partitions |
| `CMN_RUN` | `$CMN_DATA/run` | Plans (`<dataset>.csv`) and runner logs (`<dataset>.state.jsonl`) |
| `CMN_DAILY_TABLES` | `$CMN_DATA/eval` | Evaluation's daily metric tables (`<dataset>.daily.csv`), used when present |
| `CMN_CACHE` | `$CMN_DATA/frontend_cache` | Per-day results: `<source>/` for all traffic, `<source>/@dev-<hash>/` per device set |
| `CMN_HOME` | `$CMN_DATA/frontend` | Logins (`users.json`), person profiles (`profiles.json`), session key |
| `CMN_APP_DIR` | `app_pcap_to_dsm5/app` | Thesis app with `metrics/` and `fasl_config.json` |
| `CMN_FASL_CONFIG` | `$CMN_APP_DIR/fasl_config.json` | FASL weights, membership functions, θ/N/M |
| `CMN_FASL_CONFIG_PEOPLE` | `$CMN_APP_DIR/fasl_config_people.json` | criteria that replace the above for real people (C1, C4); missing file: none |
| `CMN_FASL_CONFIG_PERSONAS` | `$CMN_APP_DIR/fasl_config_personas` | folder with one configuration per scripted persona, `<dataset>.json` (criteria and core criteria, the report's main variant); missing file: `fasl_config.json` |
| `CMN_CRITERIA_SITE_KINDS` | off | `1`: sites the classification calls "social" count as networks in `F1_DistinctSocial` and `F2_MeanSocialDurSec`, next to the thesis list; chat and productivity stay on the thesis lists (variant, process/AISiteCategories.md; evaluated 05.12.: neutral on the personas; on for the real people in `portal-export-real`); recomputes the days |
| `CMN_DEVICES` | `traffic-runner/config/devices.csv` | IP → device |
| `CMN_DEVICES_REAL` | unset | The gateway's real devices (`/etc/tapingest/devices.real.csv`; the folder is mounted read-only in `deploy/docker-compose.yml`): a person added in the portal gets their phone from it with the first data; unset: only the source is filled in |
| `CMN_API` | `http://127.0.0.1:8600` | API address the Vite dev server proxies to |
| `CMN_NO_IP_CACHE` | unset | `1` turns off the `is_private_ip` memoization |
| `CMN_REFERENCE_SOURCE` | (per person) | Typical range for everybody from `pooled` (other people) or `external` (published norms); empty: chosen per person, see "Typical range" |
| `CMN_NORM_AGE_BAND` | `15-18` | Age band of the published norms (`15-18` or `19-24`), for every real person |
| `CMN_ACTIVE_PACKETS` | `50` | Packets per 5 minutes from which a device counts as "in use" (quiet window, time in use) |
| `CMN_ACTIVE_ORGS` | `0` (off) | Default for real people (no scripted persona) without their own `in_use` setting: different organisations per 5 minutes and device from which they count as "in use", instead of the packets (`process/BackgroundTraffic.md`; a person's calibrated `in_use.cutoff` takes precedence) |
| `CMN_COOKIE_SECURE` | unset | `1` marks the login cookie HTTPS-only (set it behind `tailscale serve` or another HTTPS proxy) |
| `CMN_WHISPER_URL` | `http://127.0.0.1:8601` | Local Whisper service for dictation; `off` hides the microphone buttons |
| `WHISPER_MODEL`, `WHISPER_COMPUTE`, `WHISPER_THREADS`, `WHISPER_LANGUAGE`, `WHISPER_IDLE_UNLOAD` | `small`, `int8`, `2`, detect, `600` | Settings of the Whisper service itself (see `whisper/server.py`) |

## Tests

```bash
cd frontend/backend && .venv/bin/python -m pytest
```

```bash
cd frontend/web && npm test && npm run typecheck
```

Backend: FASL parity with the Streamlit page, the gate cases, ground-truth join (plan + runner state,
blocks crossing midnight, away/planned/not-run status), export on synthetic partitions with the real
metric code (cache, incremental update, cascade, import from a daily table), logins and sessions
(hashing, expiry, forged tokens), roles (a single-profile user sees only their profile and cannot
configure), a person computed on their own devices only, and the baseline period of live sources.
Web: gate (same cases), formatting, and the overview for scripted and live profiles.

## Reading the results

- Expected outcomes are those of the **calibrated gateway config** in each profile's §9. "elevated"
  means the criterion should move but stay below the gate; "borderline" and "flag" (C9, outside the
  gate) are not scored as match or miss.
- Metric days are **calendar days** of the packet timestamps (local time), as in the thesis app. A
  symptomatic night therefore shows on the day after, and a block planned for the evening of day d
  can appear on day d + 1 in the day detail.
- Membership quirk kept from the thesis code: with `mid == hi` (most bands in `fasl_config.json`),
  μ drops to 0 at x ≥ hi instead of staying at 1. Values above the band therefore count as no evidence.
- The metric values are those of the unchanged thesis code, including implausible values (e.g. 0 or
  very large values); the UI shows them as they are so they can be checked.
