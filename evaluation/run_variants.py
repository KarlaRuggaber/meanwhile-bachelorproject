"""Table IV of the report: days over the threshold per persona, baseline / clinical, for each variant.

Only the C4 metrics differ between V3 and V4. Writes the configs, one report per variant and summary.csv into the
folder with the daily tables, so give it a copy of report-data/.

    python3 evaluation/run_variants.py evaluation <copy of evaluation/report-data>
"""

import copy
import sys
from pathlib import Path

import pandas as pd

code, eval_dir = Path(sys.argv[1]).expanduser().resolve(), Path(sys.argv[2]).expanduser()
sys.path.insert(0, str(code))
from evaluation import calibrate, compare, scoring  # noqa: E402
from evaluation.daily import APP_DIR  # noqa: E402

PERSONAS = {"gw_insomnia_a": "Ben", "gw_mdd_suicidality_a": "Maria", "gw_social_anxiety_a": "Carl"}

# C4 of 04.12. (commit 082e272): the weight of the wake time (.65) split between sleep onset and nocturnal
# micro-sessions, the thesis's weights for the rest
ONSET_C4 = {
    "C4_F1_OnsetDelayFrom2200Min": (0.35, 1), "C4_F5_NocturnalMicroSessionCount0106": (0.30, 1),
    "C4_F4_SleepDurationZAbs30d": (0.20, 1), "C4_F7_DaytimeIdleRatio0818": (0.05, 1),
    "C4_F8_NightDayTrafficRatioBytes": (0.15, 1)}


def spec(c4):
    s = copy.deepcopy(calibrate.SPEC)
    if c4:
        s["C4"] = c4
    return s


# name -> None (the thesis config) or (C4 spec, None = the thesis's; band rule)
VARIANTS = {
    "V1-thesis": None,
    "V3-wake": (None, "median-p90"),
    "V4-onset": (ONSET_C4, "median-p90"),
    # sensitivity of V4
    "V4-strict-rule": (ONSET_C4, "p90-sd"),
    "V4-without-microsessions": (calibrate.PEOPLE_C4, "median-p90"),
    "V3-strict-rule": (None, "p90-sd"),
}

rows = []
for name, variant in VARIANTS.items():
    cfg_path = APP_DIR / "fasl_config.json"
    if variant:
        c4, rule = variant
        cfg_path = eval_dir / "configs" / name
        for ds, days in calibrate.baseline_days(eval_dir, list(PERSONAS)).items():
            cfg = calibrate.build_config(days, rule, f"own baseline: {ds}", spec(c4))
            calibrate.write(cfg, cfg_path / f"{ds}.json")
    compare.report(eval_dir, cfg_path, eval_dir / f"report-{name}.md")
    for ds, persona in PERSONAS.items():
        daily = pd.read_csv(eval_dir / f"{ds}.daily.csv", parse_dates=["Date"])
        cfg = scoring.load_config(cfg_path / f"{ds}.json" if variant else cfg_path)
        s = compare.score_phases(daily, cfg)
        for crit in scoring.CRIT_KEYS:
            rows.append({"variant": name, "persona": persona, "criterion": crit,
                         "baseline": s["baseline"]["days_over_theta"].get(crit),
                         "clinical": s["profile"]["days_over_theta"].get(crit),
                         "present": s["profile"]["present"].get(crit),
                         "episode": s["profile"].get("episode")})

table = pd.DataFrame(rows)
table.to_csv(eval_dir / "summary.csv", index=False)
shown = table[table["criterion"].isin(["C1", "C2", "C4", "C6", "C8"])].copy()
shown["days"] = (shown["baseline"].astype(str) + " / " + shown["clinical"].astype(str)
                 + shown["present"].map({True: " *", False: ""}))
print(shown.pivot(index=["variant", "persona"], columns="criterion", values="days").to_string())
print("\n* present (6 of 14 clinical days). Episode anywhere:", bool(table["episode"].any()))
