# Wearables: Fitbit sleep (Google Health API) next to the network signals

Status 18.12.2026: **steps 1 to 3 and 5 done** (PR 82, approved by Thierry): the Google Cloud project, the connection
in "My week", the status for clinicians in Settings, the hourly sync on the HP and the per-night files, and the
comparison for the thesis (section 7), with the last use before the long quiet in the quiet-window chart
([QuietWindowOnset.md](QuietWindowOnset.md)). Thierry is connected and his nights sync every hour.
Still open:
- **Publishing the Google app** (section 3, step 2): it is still in "Testing", so the login ends 7 days after
  consent. Karla publishes it on Monday, 21.12.; the Branding page has to be completed first.
- **Step 4, the Fitbit sleep in the quiet-window chart** (section 6): planned, not built; a separate PR after PR 82.
- The totals for the thesis report: once the gateway has recorded Thierry for another one or two weeks.

Thierry wears a **Fitbit** (Google Health); the first version of this plan assumed a WHOOP and is kept as an
alternative in section 11.

### Decisions (18.12.)

- **It is a validation first.** The Fitbit is the ground truth for asleep and awake, as Screen Time was for "in use"
  (BackgroundTraffic.md). Order: get the nights (API), compare (section 7), then show them (section 6).
- **Through the API right away**, not a one-off export: the hourly sync also backfills, since the API has no lookback
  limit (first run: 90 days; `--since` for more).
- **Off by default; the person decides** (open question 1): only the person's own login connects, in "My week", and
  ticks who may see the nights: clinicians (ticked by default), parents and the assistant (both off). Clinicians see
  in Settings → People and devices only whether a person is connected; the nights only if the person allowed it.
  This is what Google's Limited Use rules ask for (section 2).

From the TODO of the expert call on 03.12. ([TODO_0312.md](TODO_0312.md), "Data sources": extend sources to
fitness trackers), and related to "Sleep: can the quiet window show wake-ups during the night / time to fall
asleep" (Detail tab / UI).

## Contents

1. [Why](#1-why)
2. [Fitbit data today: the Google Health API](#2-fitbit-data-today-the-google-health-api)
3. [Step 1: the Google Cloud project](#3-step-1-the-google-cloud-project-done-publishing-on-2112)
4. [Step 2: connecting a person](#4-step-2-connecting-a-person-built)
5. [Step 3: fetching every hour](#5-step-3-fetching-every-hour-hp-built)
6. [Step 4: in the portal](#6-step-4-in-the-portal-planned-not-built)
7. [Step 5: for the thesis](#7-step-5-for-the-thesis-built-cmn_frontendwearable_comparepy)
8. [Privacy and consent](#8-privacy-and-consent)
9. [Tests](#9-tests)
10. [Effort](#10-effort-rough)
11. [Other wearables: WHOOP, Apple Health](#11-other-wearables-whoop-apple-health)
12. [Open questions](#12-open-questions)
13. [Sources](#13-sources)

---

## 1. Why

- **Checks the proxy.** The portal calls the quiet window "devices quiet at night" because the network cannot tell
  asleep from away or switched off. With a wearable we can compare, night by night, when the devices went quiet with
  when the person actually slept. That says how good the network's sleep proxy is, which the thesis report needs.
- **Waking at night and time to fall asleep.** The clinicians asked whether the portal could replace pen-and-paper
  sleep protocols. The network cannot see these; the wearable can.
- **Outside the thesis scoring.** The thesis logic (metrics, membership, likelihoods, gate) stays as it is. The
  wearable is a second source shown next to the network data and labelled as such.

## 2. Fitbit data today: the Google Health API

- **The old Fitbit Web API is gone.** Google switched off the legacy Fitbit Web API and its Fitbit OAuth endpoints on
  **2 November 2026**. Fitbit data is now read through the **Google Health API** (`health.googleapis.com`, v4), with a
  **Google login** (OAuth 2.0). Old Fitbit code and examples no longer work, and the data format changed too.
- **Account:** the person's Fitbit must be linked to a Google Account, and they sign in once to the Google Health app
  on their phone. Thierry has most likely done this already (Fitbit's migration deadline was May 2026).
- **Data:** sleep with stages (deep, light, REM and **awake**, in 30-second steps), heart rate, resting heart rate,
  HRV, SpO2, steps and more, each behind its own scope (e.g. a read-only sleep scope).
- **Up to 100 users without verification:** Google's setup page caps a new, unverified app at **100 users**, in
  testing and in production; more would need a third-party security review. 100 is far more than we need.
  Third-party write-ups call the health scopes **restricted**; Google's page does not say whether they are restricted
  or sensitive. The Limited Use rules below apply to both.
- **The 7-day trap:** while the app's consent screen is in **"Testing"**, Google lets the login expire **7 days**
  after consent, so the connection would break every week. Fix: **publish** the app ("In production") before
  connecting for real; it then stays an unverified app (the login screen shows a warning), which is fine for us.
  Published, the login lasts until it is revoked or unused for about six months.
- **Google's data rules (Limited Use):** data from sensitive and restricted scopes falls under the "Limited Use"
  rules of Google's API Services User Data Policy:
  - only for features the person sees in the portal;
  - passed on to anyone else only to provide such a feature and **with the person's consent** (apart from
    security, the law or a merger);
  - **read by other people only with the person's explicit agreement** (apart from security and the law).
  - For us: clinicians, and parents if wanted, may see a person's Fitbit data only once the person has agreed
    (section 6, open question 2). The assistant sending it to Anthropic is a transfer that needs the same consent
    (open question 3). So these are Google's conditions too, not only our consent text.
- **Privacy policy and domain:** an app made available to the public must list a **privacy policy** link on its
  consent screen. Google's verification also wants the home page and the privacy policy on a domain verified in
  Google Search Console, which the tailnet address cannot be (Google cannot reach it). If publishing an unverified
  app asks for this too, the home page and the privacy policy need a small public page, e.g. on GitHub Pages.
- **Webhooks:** the Google Health API has webhooks, but they need an address reachable from the internet. Our portal
  is reachable only in the tailnet, and Tailscale Funnel is ruled out (the clinical portal would be public; see
  Notifications.md). So we **fetch the data every hour** instead.
- **Sleep stages can come late:** Fitbit computes the stages after the night; until then a night may only have a
  rough version. The hourly fetch simply updates a night when its stages arrive.

### Read in Google's docs (18.12.)

- Scope: `https://www.googleapis.com/auth/googlehealth.sleep.readonly`. The Cloud console lists it under
  **restricted** scopes ("eingeschränkte Bereiche", seen 18.12. while setting up the project): fine in "Testing";
  publishing may ask for more (section 3).
- Endpoint: `GET https://health.googleapis.com/v4/users/me/dataTypes/sleep/dataPoints:reconcile`, filtered by
  `sleep.interval.civil_end_time >= "YYYY-MM-DD"` (sleep can only be filtered by its end), at most 25 per page,
  newest first. Google recommends `reconcile` over `list`: it removes duplicates across sources and marks the main
  sleep (`metadata.mainSleep`); naps have `metadata.nap`.
- A night: `interval` (start and end in UTC with their own UTC offsets, and the civil end date), `stages` (AWAKE,
  LIGHT, DEEP, REM; ASLEEP and RESTLESS for classic logs), `shortAwakenings`, and `summary` (minutes asleep, awake,
  in the sleep period, after waking up, to fall asleep, and per stage minutes and count).
- **Time to fall asleep is 0 for automatic logs**; Google fills it only for logs the person edited. So the Fitbit
  does not give us the time to fall asleep in general (stored as "not known" unless edited).
- No "changed since" query: the sync fetches the last 3 nights again on every run.
- No numbers on rate limits; on 429 and 5xx back off exponentially.
- The Google Health profile must be linked in the Google Health app first; otherwise the API answers
  `ACCOUNT_NOT_LINKED`, which the portal shows as a message.

### Still to confirm with a test call

These come from Google's docs and third-party write-ups and are to be confirmed with a first call (e.g. in the
OAuth 2.0 Playground) and while setting up the consent screen, before any code is written:

- the switch-off of the legacy Fitbit Web API (2 November 2026; Google's pages give no date);
- the sleep format on a real night of Thierry's (the code follows the documented fields);
- what publishing an unverified app asks for: the privacy policy link, and whether its domain must be verified (the
  tailnet address cannot be; see above);
- that Google accepts the tailnet redirect URI (section 3), which only devices in the tailnet can reach.

Already confirmed on Google's setup page (05.12.): an unverified app may have up to 100 users; in "Testing" the login
expires after 7 days, and once published it lasts until revoked or unused for about six months.

## 3. Step 1: the Google Cloud project (done, publishing on 21.12.)

1. **Project:** in the Google Cloud console, create a project, e.g. "Meanwhile research prototype", and **enable the
   Google Health API** in it.
2. **OAuth consent screen:**
   - app name, support e-mail, and the portal's address as the app's home;
   - a **privacy policy** link: what is fetched, who sees it, how to disconnect, and the Limited Use rules
     (section 2). If Google wants it on a verified domain, the home page and the policy go on a small public page;
   - **Data access:** add only the scopes we need: sleep read-only (later perhaps heart rate / HRV read-only);
   - **Audience:** add Thierry's Google Account as a test user;
   - then **publish** the app (In production), so the login does not expire after 7 days (section 2).
3. **OAuth client:** type "Web application", with the redirect URI
   `https://cmn-gateway.tail24b64c.ts.net/api/wearables/google/callback`.
4. **Secrets:** client ID and client secret go into a new settings file on the HP, `/etc/default/cmn-wearables`
   (root, mode 600), typed there by whoever creates them. The container reads it through `env_file`, as it does
   `/etc/default/cmn-notify` (Notifications.md, section 7). Never in git or chat.

## 4. Step 2: connecting a person (built)

- **Where:** only in the person's own "My week" (section "Fitbit (optional)"). A clinician can sit with the person
  while they connect, but cannot connect for them. Scripted personas are not offered it.
- **Flow:**
  1. "Connect Fitbit (Google Health)" leads to Google's login page.
  2. The account owner logs in, sees the "unverified app" warning (expected), and agrees to the scopes.
  3. Google sends the browser back to the portal's callback, which swaps the code for tokens (with offline access,
     so there is a refresh token).
  - The way back only works on a device in the tailnet, which is fine for Thierry.
  4. The portal checks that the sleep scope was ticked and the Google Health profile is linked, stores the tokens
     and the choices, and fetches the first nights right away. The browser lands in My week with a message.
- **Security:**
  - a one-time `state` (10 minutes) ties the connection to the person who started it, and a cookie
    (`SameSite=Lax`, only for the callback path) ties it to their browser: the portal's own session cookie
    (`SameSite=Strict`) does not come along on Google's redirect, so the callback cannot use it;
  - tokens are stored in `<home>/wearables/tokens.json`, the state in `state.json`, both owner-only (folder 700,
    files 600) and never in git.
- **Who may see it:** the person changes the ticks at any time; the nights' endpoint checks them on every request.
- **Disconnect:** revokes the token at Google and deletes all stored Fitbit data of that person. Deleting a person's
  profile in Settings does the same.
- **Google no longer accepts it** (removed in the Google account, unused for months): the sync marks it
  "needs to be connected again", stops fetching, and My week shows "Connect again".

## 5. Step 3: fetching every hour (HP, built)

- **Timer:** `cmn-wearables.timer` at **:20**, after the network export (:10) and before the notifications (:25). It
  runs `docker exec cmn-portal-v3 python -m cmn_frontend.wearables sync`, the same pattern as `portal-notify`.
- **Each run, per connected person:**
  1. Refresh the access token if needed.
  2. Fetch the sleep data points since the last run (the last 3 nights again), page by page. The first run goes
     back 90 days; `portal-wearables --since YYYY-MM-DD` fetches from an earlier date.
  3. Update a night when its stages arrive later (section 2).
  4. Skip naps; only the main sleep of a night counts.
  5. On "too many requests" (429) or a server error, wait 1, 2 and 4 seconds and try again; then the rest waits
     for the next run and the error shows in the status.
- **Storage:** one file per person and night, `<home>/wearables/<person>/<date>.json`, with a `source` field
  (`google`, later perhaps `whoop`, `apple`), so the rest of the portal does not care where a night came from:
  - **sleep:** asleep from–to, time in bed, total sleep, time awake and how often, the stages, and the time to fall
    asleep where the API gives it (the legacy Fitbit API had it; to check in the new format with a test call);
  - **later, if wanted:** resting heart rate and HRV per night.
- **Assigning nights:** a night goes to the date it ends on (Google's civil end date), as the quiet window does
  (observed.quiet_window: 18:00 the day before to 14:00). Its times are stored as minutes from that midnight in local
  time with each entry's own UTC offset (negative: the evening before), the same unit as `quiet_start` and
  `quiet_end`, so the comparison needs no conversion. The stages are stored the same way.
- **Files:** `frontend/backend/cmn_frontend/wearables.py` (Google login, tokens, sync, storage),
  the routes in `api.py`, `web/src/components/WearableConnect.tsx`, and in `frontend/deploy/`: `portal-wearables`,
  `cmn-wearables.service` and `.timer`, `wearables.env.example`, and the `env_file` in `docker-compose.yml`.

### Setting it up on the HP (after section 3)

```bash
sudo install -m 600 -o root -g root /opt/cmn-portal-v3/frontend/deploy/wearables.env.example /etc/default/cmn-wearables
sudo nano /etc/default/cmn-wearables        # client ID and secret from the Google Cloud console
sudo docker compose -f /opt/cmn-portal-v3/frontend/deploy/docker-compose.yml up -d
sudo install -m 755 /opt/cmn-portal-v3/frontend/deploy/portal-wearables /usr/local/bin/portal-wearables
sudo install -m 644 /opt/cmn-portal-v3/frontend/deploy/cmn-wearables.service /opt/cmn-portal-v3/frontend/deploy/cmn-wearables.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cmn-wearables.timer
sudo docker exec cmn-portal-v3 python -m cmn_frontend.wearables status
```

## 6. Step 4: in the portal (planned, not built)

1. **"Devices quiet at night" chart:**
   - next to the quiet bar, a second, thin bar **"asleep (Fitbit)"** per night;
   - the tooltip gives e.g. "asleep 00:40–07:10 (6.1 h), awake 35 min in 4 times, fell asleep 25 min after going to
     bed".
   - This makes the gap between "devices quiet" and "asleep" visible at a glance, the most important point for
     clinicians. It also covers time to fall asleep and waking at night, the sleep-protocol request from the call.
2. **Day by day (later, phase 2):** rows such as "Sleep (Fitbit)" and "Resting heart rate / HRV", with the usual
   range from the person's own weeks like the other measures. No flags at first.
3. **Who sees what:**
   - **the person:** their own sleep, in their words;
   - **clinicians:** everything;
   - **parents:** open (sleep yes, heart data no?).
   - Under Google's Limited Use rules (section 2), clinicians and parents see it only once the person has agreed, so
     the connect step asks for that explicitly.
4. **Assistant (depends on open question 3 in section 12):** if allowed, it gets the Fitbit sleep per night, marked
   "from Fitbit", for clinicians and the person. It then goes to Anthropic like the rest of the data; the local model
   avoids that, and the consent text has to say so. Limited Use (section 2) allows that transfer only for a feature of
   the portal and with the person's consent. If not allowed, the assistant gets no wearable data.
5. **About the data:** new lines on what the wearable adds and what it does not. "Asleep" is the wearable's estimate,
   not a sleep lab's.

## 7. Step 5: for the thesis (built: `cmn_frontend/wearable_compare.py`)

```bash
sudo docker exec cmn-portal-v3 python -m cmn_frontend.wearable_compare --profile thierry          # report
sudo docker exec cmn-portal-v3 python -m cmn_frontend.wearable_compare --profile thierry --csv -  # one row per night
```

What it compares, per Fitbit night (the date it ends on), with the person's own "in use" rule and with the plain
packet rule:

- the quiet window against fell asleep / woke up / length: bias, SD, Bland-Altman limits, mean absolute difference,
  share within 15 / 30 / 60 minutes;
- 5-minute slots from 18:00 to 14:00: in use while asleep, device use while awake in bed, the waking episodes with
  device use, and over the window asleep-and-quiet, quiet-is-asleep, awake-and-in-use and Cohen's kappa (awake
  without a device is common, so the network is expected to miss much of the time awake);
- the thesis metrics of the day record: C4_F1 onset and C4_F2 wake (left out when clamped at 04:00) against the
  Fitbit, and C4_F5 micro-sessions against the Fitbit's waking episodes 01-07 (Spearman);
- left out of the summary, each counted: away periods of the care plan; Fitbit sleeps with less than an hour
  between 00:00 and 06:00 (not a night); nights with a gap in the gateway's recording before the devices came back
  in the morning, under each rule (one gap over 15 minutes, or over 30 minutes in all). The day records store
  which 5-minute slots the gateway recorded for anybody (`recorded_slots`) and which ones the person's devices
  sent something in (`own_slots`): the ingest only writes a person's file when their devices sent something, so a
  silent phone is no gap. Nights in which only the person's devices were silent for 2 h or more are kept and
  counted; and everything, unless the person ticked the research box in My week.

First finding (18.12.): the quiet window often starts before falling asleep, because short phone uses after midnight
are merged into it. Options for Thierry's review: [QuietWindowOnset.md](QuietWindowOnset.md).

The original plan for this step:

- An evaluation script, e.g. `evaluation/wearable_compare.py`, for Thierry's nights. It compares the quiet window
  with the Fitbit's sleep onset and wake time:
  - the average difference in minutes;
  - how often the two lie within 30 minutes of each other;
  - the nights with the biggest gaps, and why (devices left on, phone in bed).
- **Result:** a short validation paragraph in the report on how good the network proxy for sleep is. It is a single
  person, so it is a case study, not a validation study.

## 8. Privacy and consent

- **Sensitive health data from a third party:**
  - minimal scopes (sleep only at first), read-only;
  - the data stays on the HP;
  - the client secret and tokens are owner-only and never in git.
- **Consent:** Google's own consent screen covers sharing with our app. The portal's onboarding needs a sentence
  too: what is fetched, who sees it, and how to disconnect. Because of Limited Use (section 2), the person agrees
  explicitly that clinicians (and parents, if decided) see it and, if the assistant gets it, that it goes to
  Anthropic. The privacy policy linked from Google's consent screen says the same (section 3).
- **Personas:** the scripted personas have no wearable data. The feature only shows up for real people who connected
  an account.

## 9. Tests

- **Backend, without network:**
  - recorded example responses from the Google Health API;
  - token refresh, paging and 429 handling;
  - a night whose stages arrive in a later run;
  - skipping naps;
  - assigning nights across midnight and time zones;
  - disconnect revokes and deletes everything;
  - only the right logins may connect.
- **Frontend:**
  - the connect button and its states;
  - the second bar in the quiet chart;
  - the tooltip text.
- **For real:** connect Thierry's account, let the first sync run, and compare a few nights by hand with the Fitbit
  app.

## 10. Effort (rough)

| Part | Time |
|---|---|
| Google Cloud project, consent screen, client, settings file | 30 min |
| Privacy policy for the consent screen (on a public page if Google wants a verified domain) | ¼ day |
| Connect flow and token storage (Google OAuth) | ½ day |
| Hourly sync, storage, timer | ½–1 day |
| Quiet-chart overlay, person view, About the data | ½ day |
| Assistant context (only if open question 3 is yes) | ¼ day |
| Evaluation script and paragraph | ½ day |
| **Total** | **about 2½–3 days** |

## 11. Other wearables: WHOOP, Apple Health

The storage and the display are written for any source (section 5), so another wearable only needs its own
connection and fetching.

### WHOOP (the first version of this plan)

- **API:** WHOOP's official developer API v2 (OAuth 2.0), with sleep, recovery (HRV, resting heart rate, SpO2, skin
  temperature) and daily strain.
- **Limit:** a new app starts on the Sandbox tier, up to 10 members without review.
- **Fetching:** hourly, as above; its webhooks would need a public address too.
- **Effort on top of Fitbit:** about one day (WHOOP login, fetching, mapping, tests).

### Apple Health

Apple Health keeps everything on the iPhone and has **no web API**: only an app running on the iPhone can read the
data and send it. So instead of the HP fetching, **the phone has to send**. For sleep it needs an Apple Watch (or
another tracker that writes into Health).

1. **"Health Auto Export" app (recommended, if it should run continuously):**
   - its paid automations send the data as JSON to our own endpoint (e.g. `POST /api/wearables/apple`, with one
     secret token per person), reachable through the Tailscale app or the study VPN (MobileDataVPN.md);
   - iOS decides when apps may run in the background, so the data arrives irregularly, at the latest when the app is
     opened;
   - how it authenticates and its exact JSON format need a test export first.
2. **One-off upload of the Health export (for a demo or a backfill):** "Export All Health Data" gives a ZIP with one
   large XML file, read once through an upload in "My week"; manual only, large, no date range.
3. **An aggregator such as Terra or Thryve:** one API for many wearables, but paid, and the data goes through them.
4. **Our own iOS app with HealthKit:** the cleanest, but far too much work before the presentation.

**Effort on top of Fitbit:** about one day with option 1.

## 12. Open questions

1. ~~**Who connects:**~~ only the person, in My week (decided 18.12.).
2. **Parents:** should they see the Fitbit sleep? And heart data? (Only with the person's explicit agreement; Limited
   Use, section 2.)
3. **Assistant:** may it get the Fitbit data, which then goes to Anthropic? (Besides our consent text, Google's
   Limited Use rules apply; section 2.)
4. ~~**Phase 1:**~~ sleep only; first the comparison for the thesis, then the overlay (decided 18.12.).
5. **Google account:** is Thierry's Fitbit linked to his Google Account and the Google Health app? And who creates the
   Google Cloud project (and holds it), and where does the privacy policy live?
6. **Other wearables:** does anyone else in the study wear a WHOOP or an Apple Watch?

## 13. Sources

Fitbit / Google Health API:

- [Google Health API: set up Google Cloud and OAuth](https://developers.google.com/health/setup)
- [Google Health API: sleep](https://developers.google.com/health/data-types/sleep)
- [Google Health API: migration and API specifications](https://developers.google.com/health/migration/api-specifications)
- [Google Health API: first call with the OAuth Playground](https://developers.google.com/health/codelabs/make-your-first-api-call-using-oauth2-playground)
- [Google: OAuth production readiness (7-day tokens in Testing)](https://developers.google.com/identity/protocols/oauth2/production-readiness/overview)
- [Google API Services User Data Policy (Limited Use, privacy policy)](https://developers.google.com/terms/api-services-user-data-policy)
- [Google: verification requirements (authorized domains, home page, privacy policy)](https://support.google.com/cloud/answer/13464321)
- [Validic: Fitbit to Google Health API migration timeline](https://help.validic.com/space/VCS/5535203416)
- [Terra: how the new Google Health API works](https://tryterra.co/blog/everything-you-need-to-know-about-google-health-new-api)
- [Thryve: Fitbit API deprecation](https://www.thryve.health/blog/fitbit-api-deprecation)
- [DEV: the Fitbit Web API was switched off on 2 November](https://dev.to/msavas2544/the-fitbit-web-api-was-switched-off-on-2-november-heres-a-python-path-to-the-google-health-api-38kg)
- [Fitbit Web API (legacy): sleep log by date](https://dev.fitbit.com/build/reference/web-api/sleep/get-sleep-log-by-date/)

WHOOP:

- [WHOOP developer: OAuth](https://developer.whoop.com/docs/developing/oauth)
- [WHOOP API reference](https://developer.whoop.com/api/)
- [WHOOP app approval and tiers](https://developer.whoop.com/docs/developing/app-approval)

Apple Health:

- [Open Humans wiki: Apple Health](https://Wiki.Openhumans.org/wiki/Apple_Health)
- [Health Auto Export (App Store)](https://apps.apple.com/app/id1115567069)
- [Health Auto Export wiki](https://github.com/Lybron/health-auto-export/wiki)
