# evaluation

Evaluates the live run (25.10–22.11) against the profiles: per persona, the **baseline phase** (tier-0 profile, 26.10–08.11) against the **clinical phase** (09.11–22.11), with the thesis app's own metric and scoring code.

Why not the app: its Early Signs page keeps every loaded day in Streamlit's cache (`st.cache_data`, up to 256 entries). On 13.11, with 20 days of three personas, it was killed for out-of-memory on the gateway (4.9 GB) and twice on a laptop (8 GB, then 24 GB Docker memory). Here a day is computed and released before the next one: 1.5–7 GB per persona, about 76 s per day with ~900 k rows. (Since PR #17, 17.11, the app also computes each day in its own process and no longer runs out of memory: all 61 days of the three personas in 48 min, peak 3.8 GB. The evaluation stays separate because it compares the baseline and clinical phase with the expected directions in `expectations.yaml`.)

```
evaluation/
  expectations.yaml     expected direction per metric and criterion, from the profiles' §9 and thesis-alignment §5
  evaluation/
    daily.py            daily metrics per dataset: the page's compute_all_daily, one day at a time
    scoring.py          L_k, N-of-M gate, episode: the page's functions, taken from its source with `ast`
    compare.py          baseline vs. clinical phase per metric (Cliff's d) and per criterion, C9 flag, report
  configs/own-median-p90/  the recommended gateway config, one file per persona (calibrate --scope per-dataset)
    calibrate.py        gateway config: the thesis bands re-tuned on the baseline days only (thesis-alignment §4)
    cli.py              python -m evaluation {daily,compare,calibrate}
  tests/
  report-data/          the daily values of the three personas behind the report (scripted, no real people)
  run_variants.py       Table IV of the report from these values
```

Needs pandas 2, pyarrow, numpy and PyYAML (the app's metric code is imported from `app_pcap_to_dsm5/app/metrics/`, unchanged).

## The report's numbers

Table IV of the report needs only the daily values in `report-data/`, no gateway and no recordings. The script writes its results next to them, so work on a copy:

```bash
cp -r evaluation/report-data /tmp/table4                     # from the root of the repository
python3 evaluation/run_variants.py evaluation /tmp/table4    # V4-onset is the table in the report
```

## Usage

The data stays outside git and outside cloud folders (it contains the visited domains): `~/cmn-data/`. [gateway/README.md](../gateway/README.md#13-repeating-the-run-with-the-personas) (step 13) has the commands that copy it from the gateway and go from there to Table IV.

The dates below are those of our run. For your own run, enter your first day and the day 28 days later. The table in the report comes from `run_variants.py` (variant `V4-onset`), the commands below are the other comparisons.

```bash
cd evaluation
python3 -m pytest -q
# daily metrics, one CSV per persona (6–15 min per persona for all 29 days since PR #17; the three can run in parallel)
python3 -m evaluation daily --first 2026-10-25 --last 2026-11-22             # all three personas
python3 -m evaluation daily --dataset gw_mdd_suicidality_a --day 2026-11-12  # one day
# comparison and scoring with the original thesis config
python3 -m evaluation compare                                  # -> ~/cmn-data/eval/report.md (+ .metrics.csv)
python3 -m evaluation compare --config path/to/fasl_config_gateway.json --out ~/cmn-data/eval/report-gateway.md
python3 -m evaluation compare --all-metrics                    # also every other metric that changed
# gateway config (thesis-alignment §4): bands from the baseline days only, then the same comparison
python3 -m evaluation calibrate --scope per-dataset            # -> configs/own-median-p90/<dataset>.json (recommended)
python3 -m evaluation compare --config configs/own-median-p90 --out ~/cmn-data/eval-gateway/report-own-median-p90.md
python3 -m evaluation calibrate                                # -> app_pcap_to_dsm5/app/fasl_config_gateway.json (pooled, comparison)
python3 -m evaluation compare --config ../app_pcap_to_dsm5/app/fasl_config_gateway.json --out ~/cmn-data/eval-gateway/report-pooled-median-p90.md
# stricter rule: add --rule p90-sd to calibrate
# variant: calls and games to the peer stack (10.43.0.0/24) counted as internet up/download
python3 -m evaluation daily --peer-external --first 2026-10-25 --last 2026-11-22 --out ~/cmn-data/eval-peer
python3 -m evaluation daily --site-kinds ~/cmn-data/site-lists --out ~/cmn-data/eval-kinds   # variant: site classification in the criteria
python3 -m evaluation calibrate --eval ~/cmn-data/eval-kinds --scope people   # -> app_pcap_to_dsm5/app/fasl_config_people.json (C1, C4 for real people; a table with --site-kinds)
python3 -m evaluation calibrate --scope personas              # -> app_pcap_to_dsm5/app/fasl_config_personas/<dataset>.json (the portal's config for the personas)
python3 -m evaluation compare --eval ~/cmn-data/eval-peer --out ~/cmn-data/eval-peer/report.md
```

`daily` writes `~/cmn-data/eval/<dataset>.daily.csv`: one row per day with the page's base record, every criterion metric under its `dist_col`, and `phase`/`profile` from the scheduler plan (`~/cmn-data/run/<dataset>.csv`). A criterion that raises is skipped for that day, as on the page, but counted and printed.

## Method

- **Same numbers as the app.** `daily.py` repeats the page's `load_day_dataframe` (partitions by start day, `enrich_with_hostnames`, `drop_background`) and `compute_all_daily` (base record, then each criterion with the earlier days as history), per dataset. `scoring.py` executes the page's `mf_tri`, `mf_exp_ramp`, `mf_clip01`, `mf_value`, `fasl_score` and `gate_present` from the page source, so a change on the page is picked up automatically.
- **Per persona, per phase.** The warm-up Sunday is left out. Each phase is scored on its own days (the page scores the last M days of a selection).
- **Change of a metric:** Cliff's d = P(clinical > baseline) − P(clinical < baseline); |d| ≥ 0.33 (medium effect) counts as a change. It is rank-based, so outliers and skewed metrics (packet counts) don't dominate, and it works with 14 vs. 14 days. The run of 13.11 had only 4 clinical days and was preliminary; the final result (27.11) is below.
- **Verdict** against `expectations.yaml`: *as expected*, *opposite*, *no change*, and for metrics that should stay put *unchanged (ok)* or *changed (expected none)*.
- **Two configs** (thesis-alignment §4): the original thesis config (`fasl_config.json`) shows how the Dataset-B tuning transfers; a calibrated gateway config (tuned on the baseline days only) shows whether the logic works once calibrated. The calibration is a separate decision.
- **Site-kinds variant** (`--site-kinds HOME`): the portal's site classification (process/AISiteCategories.md) in the criteria: a site of kind "social" counts as a network in `F1_DistinctSocial` and `F2_MeanSocialDurSec`, next to the thesis list; chat and productivity stay on the thesis lists. HOME holds the public lists (`site_lists.sqlite`) and the stored model answers (`site_categories.json`), if any. Result of 05.12. (process/AISiteCategories.md): counted as chat and productivity (first version) the kinds turned C2 the wrong way for MDD and SAD; for the networks only they leave every criterion as with the thesis lists.
- **Peer variant** (`--peer-external`): the app counts upload/download only between a private and a public address. The runner's calls and games go to the peer stack on the gateway (10.43.0.0/24, private), so the app ignores them in every up/down metric (`up_bytes_today`, `F4_DownUpRatio`, `C6_F4`, …); with real Zoom/Discord servers they would count. The variant treats that network as public in the evaluation process only (the app is unchanged). Over the whole run (25.10–22.11) it changes the up/down metrics: `F4_DownUpRatio` goes from *opposite* to *no change* (MDD) and *as expected* (SAD). With the thesis config no criterion changes (run of 27.11). Recomputed on 22.12. with the variants of the report (Table IV) and the corrected open bands (see "Gateway config" below), no criterion changes between present and absent either, but C1 gets more days over the threshold in every variant with the median-p90 rule: MDD from 3 / 9 to 3 / 10 (baseline / clinical, present in both), SAD from 0 / 1 to 1 / 4 (absent in both). Every other count stays the same, and the strict rule and the thesis config show no change at all. Output: `~/cmn-data/eval-report-peer-2212`.

## Results (live run 25.10–22.11, run of 27.11)

All 29 days recomputed per persona with the current metric code: 14 baseline days against 14 clinical days, original thesis config (`fasl_config.json`). The days up to 12.11 are identical to the run of 13.11 (85 metrics, both variants), so the speed-up of PR #17 did not change any value. Reports on the laptop: `~/cmn-data/eval/report.md`, `report-all.md` (every metric that changed), `report.metrics.csv`, and `~/cmn-data/eval-peer/report.md`.

**Criteria and episode.** With the thesis config no criterion reaches the gate (L_k ≥ θ on 6 of 14 days) for any persona, and no episode is detected. That is correct for insomnia and SAD (expected: no episode), but not for MDD (expected: borderline). C4 is over θ on more baseline than clinical days (MDD 6 vs. 2, SAD 7 vs. 3, insomnia 1 vs. 0), so the Dataset-B tuning does not transfer to the gateway data. C9 has no rule in the thesis config (`"C9": {}`), so its L is always 0, although MDD has crisis-line hits on 4 clinical days (11., 14., 18. and 22.11) and on no baseline day. For a flag (any hit) that is the expected signal; Cliff's d stays at 0.29 because 10 of the 14 days have none.

**Metrics** (medians per phase):

| Persona | As expected | Opposite | No change | Stable metrics (expected unchanged) |
|---|---|---|---|---|
| Insomnia | 2 of 5 | 0 | 3 | 6 of 6 unchanged |
| MDD | 7 of 16 (+1 without values) | 4 | 5 | – |
| SAD | 0 of 5 | 2 | 3 | 4 of 6 unchanged |

Insomnia (9to5-worker → insomnia-moderate):

| Metric | Expected | Baseline | Clinical | Cliff's d | Verdict |
|---|---|---|---|---|---|
| `F8_NightDayRatioPkts` | up | 0 | 0.0269 | 0.245 | no change |
| `C4_F1_OnsetDelayFrom2200Min` | up | 145.7 | 176.4 | 0.48 | as expected |
| `C4_F5_NocturnalMicroSessionCount0106` | up | 0 | 1.5 | 0.571 | as expected |
| `C4_F8_NightDayTrafficRatioBytes` | up | 0 | 0.0294 | 0.265 | no change |
| `C4_F4_SleepDurationZAbs30d` | up | 0.937 | 1.12 | 0.161 | no change |
| `C2_F1_UniqueSLD`, `C2_F3_ChatSessionCount`, `C2_F4_MeanUpstreamRateBps`, `C2_F6_ProductivityHits`, `C8_F2_DNSBurstRatePerHour`, `C8_F4_RepeatedQueryRatio60m` | unchanged | | | \|d\| < 0.1 | unchanged (ok) |

MDD (student → mdd-severe-suicidality):

| Metric | Expected | Baseline | Clinical | Cliff's d | Verdict |
|---|---|---|---|---|---|
| `F8_NightDayRatioPkts` | up | 0.232 | 0.898 | 0.673 | as expected |
| `F7_HourlyCV` | down | 1.57 | 1.73 | 0.235 | no change |
| `F1_DistinctSocial` | down | 161.0 | 137.5 | -0.357 | as expected |
| `F4_DownUpRatio` | up | 44.2 | 34.3 | -0.592 | opposite (peer variant: no change) |
| `C2_F1_UniqueSLD` | down | 161.5 | 140.0 | -0.332 | as expected |
| `C2_F3_ChatSessionCount` | down | 16.5 | 15.5 | -0.209 | no change |
| `C2_F4_MeanUpstreamRateBps` | down | 9,933 | 13,869 | 0.633 | opposite |
| `C2_F6_ProductivityHits` | down | 4,014 | 245.0 | -0.367 | as expected |
| `C4_F1_OnsetDelayFrom2200Min` | up | 157.9 | 181.3 | 0.786 | as expected |
| `C4_F4_SleepDurationZAbs30d` | up | 0.613 | 0.52 | -0.0714 | no change |
| `C4_F5_NocturnalMicroSessionCount0106` | up | 0 | 1 | 0.571 | as expected |
| `C4_F8_NightDayTrafficRatioBytes` | up | 0.277 | 1.02 | 0.653 | as expected |
| `C6_F8_FirstActivityMin` | up | 556.0 | 288.0 | -0.388 | opposite |
| `C6_F9_ActivationDelayVsBase28d` | up | – | – | – | no values |
| `C8_F2_DNSBurstRatePerHour` | up | 13.1 | 10.0 | -0.582 | opposite |
| `C8_F4_RepeatedQueryRatio60m` | up | 0.941 | 0.942 | 0.0816 | no change |
| `C9_F1_CrisisLineHits` | up | 0 | 0 | 0.286 | no change (hits on 4 clinical days, see above) |

SAD (student → social-anxiety-moderate):

| Metric | Expected | Baseline | Clinical | Cliff's d | Verdict |
|---|---|---|---|---|---|
| `F4_DownUpRatio` | up | 44.5 | 37.1 | -0.51 | opposite (peer variant: as expected) |
| `F8_NightDayRatioPkts` | up | 0.137 | 0.144 | -0.0204 | no change |
| `C2_F4_MeanUpstreamRateBps` | down | 9,667 | 9,425 | 0.0306 | no change |
| `C2_F7_SocialOutgoingShareUp` | down | 0.0218 | 0.0257 | 0.48 | opposite |
| `C4_F8_NightDayTrafficRatioBytes` | up | 0.178 | 0.146 | -0.0612 | no change |
| `C2_F1_UniqueSLD` | unchanged | 159.0 | 149.0 | -0.418 | changed down (expected none) |
| `C4_F1_OnsetDelayFrom2200Min` | unchanged | 157.1 | 181.0 | 0.341 | changed up (expected none) |
| `C2_F3_ChatSessionCount`, `C2_F6_ProductivityHits`, `C8_F2_DNSBurstRatePerHour`, `C8_F4_RepeatedQueryRatio60m` | unchanged | | | \|d\| ≤ 0.30 | unchanged (ok) |

**Compared with the preliminary run of 13.11** (4 clinical days), several verdicts moved: MDD `F7_HourlyCV` and `C8_F4` from *opposite* to *no change*, `C2_F3` from *as expected* to *no change*, `C6_F8` from *no change* to *opposite*; SAD `F8` and `C4_F8` from *opposite* to *no change*, `C4_F1` from *changed down* to *changed up*; insomnia `C4_F1` from *no change* to *as expected*, `C4_F4` from *as expected* to *no change*, and `C8_F2` is now unchanged as expected.


## Gateway config (calibrated, run of 04.12, review fixes the same day)

`calibrate.py` implements thesis-alignment §4. The thesis logic (metrics, membership, L_k, N-of-M gate, episode rule) is unchanged; only the config is new:

- **Bands from the baseline days only** (26.10–08.11), never from the clinical phase.
- **One-sided, open bands** (outer end 1e30): a value beyond the indicator point has μ = 1 (B4). Until 22.12. the end was 1e9, which gave μ = 0.9999999998 there, so a day whose score is θ itself (0.35 + 0.25 with both metrics beyond their point) was not counted. On the final run this moves C1 of MDD from 2 / 6 to 3 / 9, its C8 from 0 / 0 to 1 / 0, and C8 of SAD from 3 / 5 to 3 / 6 (present); insomnia, C4 and the episodes stay the same. The tables below were computed before that.
- **Directions as the thesis defines them**, which fixes C1_F1 and C1_F7 (B9).
- **C4 as the thesis has it** in the gateway and own-baseline configs (C4_F2 back since its night window crosses midnight, B3). Real people get another C4 and a new `F1_DistinctSocial` band (`--scope people`, thesis-alignment §4 item 2).
- **C6 added** with the DEFAULT_CFG weights; `C6_F9` has no values in the run and is left out (its weight moves to `C6_F8`).
- **Core = C1 + C2** (B2). **C9** stays out of the gate and is reported as a flag (B8), with the portal's threshold (`observed.sensitive_metrics`, imported): a day is flagged when any measurable C9 metric is above the person's baseline (mean + 2 SD, or above zero when it was always 0 before); `C9_F4` is not measurable and never counts. Every report has that line. Two differences to note: this is stricter than thesis-alignment §4, which shows *any* crisis-line hit; and it is not the portal's flag in every detail, since the portal takes the baseline from complete days only and drops a hit without a matching site visit, so a borderline day can differ.
- Two rules, because there is no clinical data to tune on: `median-p90` (μ = 0 at the baseline median, 1 at its 90th percentile) and `p90-sd` (0 at the 90th percentile, 1 one SD further).
- Scopes for the evaluation (`people` and `personas` write what the portal scores real people and the scripted personas with, thesis-alignment §4; `personas` is the report's main variant, as `per-dataset` but with sleep onset and nocturnal micro-sessions in C4):
  - **`per-dataset`, the recommended variant:** each persona's own baseline, the deviation model of the portal. Committed in `evaluation/configs/own-median-p90/` (one file per persona; for the evaluation, the app loads one config for everyone).
  - **`pooled`, the comparison variant:** one config from all three baselines, as the thesis has one config; written to `app_pcap_to_dsm5/app/fasl_config_gateway.json` (the app still loads `fasl_config.json` by default). **Known false positive:** insomnia's 9-to-5 baseline has no productivity hits on most days, so the pooled band of `C2_F6_ProductivityHits` ends at 0 (`mid` 0.0) and every such day is μ = 1; with fewer chats than the students this makes C2 "present" in insomnia's baseline too (5 / 6, table below). Don't use it as "the gateway config" without that caveat.
- Default output paths don't depend on the current folder (`APP_DIR`, `evaluation/configs/`).
- **Metrics without a usable band are left out** and their weight goes to the rest of the criterion: no finite values, a constant baseline, or a band that can't be reached because it starts at the metric's own edge (productivity hits whose baseline median is already 0 can't go lower; a share already at 1.0 can't go higher). Non-finite values (ratios with a zero denominator) are ignored. Without spread on the worse side the full point lies one SD further out, clamped to the metric's range; a metric that is 0 on most baseline days and can rise (nocturnal micro-sessions) keeps its band. The `_calibration` key of each file lists what was left out.

The `_calibration` key in the file records rule, source and left-out metrics; the app ignores unknown keys.

**Criteria present in the clinical phase** (days with L ≥ θ, baseline / clinical; present = ≥ 6 of 14):

| Config | Insomnia (expected: C4) | MDD (expected: C1, C2, C4, C8; episode borderline) | SAD (expected: none) |
|---|---|---|---|
| Thesis `fasl_config.json` | none (C4 1 / 0) | none (C4 6 / 2) | none (C4 7 / 3) |
| Pooled, median-p90 | **C4 0 / 6**, C2 5 / 6 (see below) | **C4 0 / 9** | none |
| Pooled, p90-sd | none | none | none |
| Own baseline, median-p90 | **C4 2 / 6** | **C4 0 / 11** | none (C2 3 / 4, C8 2 / 5) |
| Own baseline, p90-sd | none | none (C4 0 / 2) | none |

No variant detects an episode (expected only for MDD, borderline). C9 flag (portal rule, every C9 metric): MDD 0 baseline days, 4 clinical days (11., 14., 18., 22.11., all `C9_F1_CrisisLineHits`); the other personas 0 / 0.

- **Sleep (C4) is detected** for insomnia and MDD once the bands fit the data, and not for SAD; on the MDD baseline never.
- **C1, C2 and C8 stay below the gate for MDD.** The metrics moved less than the profile's targets (`C2_F1_UniqueSLD` −13 % against −40 to −50 %), calls to the peer stack don't count as upload (counting them changes C1, not C2 or C8, see the peer variant), `C8_F2` fell instead of rising (less study traffic removed more bursts than the fragmented checks added), and `C8_F4` is already at 0.93 on baseline days.
- **Pooled bands mistake a person for a symptom:** insomnia's 9-to-5 baseline has 0 productivity hits on most days and fewer chat sessions than the students (median 7 against 14 to 16), so with pooled bands C2 is "present" in its baseline too (5 / 6). Per-persona bands remove that.
- **The strict rule detects nothing**: the clinical shifts are mostly within one SD beyond the baseline's 90th percentile.
- Caveat: the baseline counts are in-sample (the same 14 days set the bands), so they are an optimistic false-positive rate.
