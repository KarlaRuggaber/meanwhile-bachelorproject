"""Evaluation tests: effect size and verdicts, the page's scoring functions, the gate, the day loop."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from evaluation import calibrate, compare, daily, scoring


def test_cliffs_delta():
    assert compare.cliffs_delta([5, 6, 7], [1, 2, 3]) == 1.0
    assert compare.cliffs_delta([1, 2, 3], [5, 6, 7]) == -1.0
    assert compare.cliffs_delta([1, 2], [1, 2]) == 0.0
    assert compare.cliffs_delta([np.nan], [1]) is None
    assert compare.direction(0.33) == "up" and compare.direction(-0.5) == "down"
    assert compare.direction(0.2) == "no change" and compare.direction(None) == "n/a"


def _daily(metric: str, base: list[float], prof: list[float]) -> pd.DataFrame:
    rows = [{"Date": pd.Timestamp("2026-10-26") + pd.Timedelta(days=i), "phase": "baseline", metric: v}
            for i, v in enumerate(base)]
    rows += [{"Date": pd.Timestamp("2026-11-09") + pd.Timedelta(days=i), "phase": "profile", metric: v}
             for i, v in enumerate(prof)]
    return pd.DataFrame(rows)


@pytest.mark.parametrize("expected, base, prof, verdict", [
    ("up", [1, 2, 3, 2], [5, 6, 7], "as expected"),
    ("up", [5, 6, 7], [1, 2, 3], "opposite"),
    ("down", [5, 6, 7], [1, 2, 3], "as expected"),
    ("up", [1, 2, 3], [2, 2, 2], "no change"),
    ("unchanged", [1, 2, 3], [2, 2, 2], "unchanged (ok)"),
    ("unchanged", [1, 2, 3], [9, 9, 9], "changed up (expected none)"),
])
def test_verdicts(expected, base, prof, verdict):
    df = _daily("M", base, prof)
    exp = {"metrics": {"M": expected}} if expected != "unchanged" else {"unchanged": ["M"]}
    (row,) = compare.compare_metrics(df, exp)
    assert row.verdict == verdict
    assert row.n_base == len(base) and row.n_prof == len(prof)


def test_missing_metric_is_reported():
    (row,) = compare.compare_metrics(_daily("M", [1], [2]), {"metrics": {"X": "up"}})
    assert row.verdict == "metric missing"


def test_page_functions_are_loaded_from_the_page_source():
    cfg = scoring.load_config(scoring.APP_DIR / "fasl_config.json")
    fn = scoring.load_page_functions(cfg)
    assert set(fn) == set(scoring.FUNCTIONS)
    # thesis shape mid = hi: values at or above hi score 0 (thesis-alignment §4)
    assert fn["mf_tri"](50, 20, 80, 80) == 0.5
    assert fn["mf_tri"](80, 20, 80, 80) == 0.0
    # one-sided, open upper end
    assert fn["mf_tri"](5000, 20, 80, calibrate.OPEN) == 1.0
    assert fn["mf_tri"](5000, 20, 80, 1e9) < 1.0                     # why the open end is not 1e9
    assert fn["gate_present"](pd.Series([0.7] * 6 + [0.1] * 8), theta=0.6, need_days=6, window=14)
    assert not fn["gate_present"](pd.Series([0.7] * 5 + [0.1] * 9), theta=0.6, need_days=6, window=14)


def test_likelihoods_and_episode():
    cfg = {"M": 14, "N": 6, "theta": 0.6, "tau": 1.0, "core_symptoms": ["C2"],
           **{c: {f"{c}_X": {"w": 1.0, "mf": {"type": "tri", "lo": 0, "mid": 10, "hi": 1e9}}}
              for c in scoring.CRIT_KEYS}}
    days = pd.DataFrame({"Date": pd.date_range("2026-11-09", periods=14),
                         **{f"{c}_X": [20.0] * 14 for c in scoring.CRIT_KEYS[:5]},
                         **{f"{c}_X": [0.0] * 14 for c in scoring.CRIT_KEYS[5:]}})
    lk = scoring.likelihoods(days, cfg)
    assert lk["L_C1"].tolist() == pytest.approx([1.0] * 14) and lk["L_C9"].tolist() == [0.0] * 14
    g = scoring.gate(lk, cfg)
    assert g["total_present"] == 5 and g["core_present"] and g["episode"]
    cfg["core_symptoms"] = ["C7"]
    assert not scoring.gate(lk, cfg)["episode"]


def test_day_loop_on_a_tiny_dataset(tmp_path):
    """Two partitions on two days; each day only sees its own packets and the earlier days as history."""
    ds = tmp_path / "gw_test_a"
    ds.mkdir()
    for day, n in (("20261109", 50), ("20261110", 80)):
        ts = pd.date_range(f"{day[:4]}-{day[4:6]}-{day[6:]} 10:00", periods=n, freq="10s")
        pd.DataFrame({
            "Timestamp": ts, "Date": ts.date, "Hour": ts.hour, "Protocol": "TCP",
            "Source IP": "10.42.1.21", "Destination IP": "93.184.216.34", "Source Port": 50000,
            "Destination Port": 443, "TCP Flags": "PA", "Length": 1000, "IsDNS": False,
            "DNS_QNAME": None, "DNS_QTYPE": None, "DNS_ANS_NAME": None, "DNS_ANS_IPS": None,
        }).to_parquet(ds / f"gw_test_a__{day}_1000.parquet")
    table, errors = daily.compute_dataset(ds, log=lambda *_: None)
    assert table["Date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-11-09", "2026-11-10"]
    assert "C2_F1_UniqueSLD" in table.columns


def test_peer_external_variant_counts_calls_as_upload():
    import metrics.common as common
    import metrics.base_features as bf
    original = common.is_private_ip
    try:
        assert not common.is_outbound("10.42.1.41", "10.43.0.13")      # app as is: call to the peer is neither
        daily.peer_external()
        assert common.is_outbound("10.42.1.41", "10.43.0.13")          # variant: upload
        assert common.is_inbound("10.43.0.13", "10.42.1.41")           # and download
        assert not common.is_outbound("10.42.1.41", "10.42.1.1")       # DNS to the gateway stays local
        assert bf.is_private_ip is common.is_private_ip                # modules that imported it by name follow
    finally:
        for mod in (common, bf):
            mod.is_private_ip = original


def test_calibrated_band_is_one_sided_and_open():
    fn = scoring.load_page_functions({})
    base = pd.Series([10.0, 11, 12, 13, 14, 15, 16, 17, 18, 19])
    up = calibrate.band(base, +1, "median-p90")
    mu = lambda x, mf: fn["mf_value"](x, mf["lo"], mf["mid"], mf["hi"], mf["invert"], mf["type"])
    assert mu(base.median(), up) == 0.0 and mu(1_000.0, up) == pytest.approx(1.0, abs=1e-5)   # far beyond stays 1 (B4)
    assert 0 < mu(16.0, up) < 1 and mu(5.0, up) == 0.0
    down = calibrate.band(base, -1, "median-p90")
    assert mu(base.median(), down) == 0.0 and mu(-1_000.0, down) == pytest.approx(1.0, abs=1e-5)
    strict = calibrate.band(base, +1, "p90-sd")
    assert strict["lo"] > up["lo"] and strict["mid"] > up["mid"]
    assert calibrate.band(pd.Series([3.0] * 5), +1, "median-p90") is None          # constant baseline


def test_build_config_drops_constant_metrics_and_keeps_weight_sum():
    cols = {m: np.linspace(1, 14, 14) for ms in calibrate.SPEC.values() for m in ms}
    cols["C6_F9_ActivationDelayVsBase28d"] = [np.nan] * 14
    cfg = calibrate.build_config(pd.DataFrame(cols), "median-p90", "test")
    assert list(cfg["C6"]) == ["C6_F8_FirstActivityMin"] and cfg["C6"]["C6_F8_FirstActivityMin"]["w"] == 1.0
    # C4 as the thesis has it (C4_F2 back since the night window crosses midnight, B3)
    assert list(cfg["C4"])[0] == "C4_F2_WakeAfter0400Min" and cfg["core_symptoms"] == ["C1", "C2"]
    assert sum(s["w"] for s in cfg["C1"].values()) == pytest.approx(1.0)
    assert cfg["C9"] == {} and "C6_F9_ActivationDelayVsBase28d" in cfg["_calibration"]["left_out"]


def test_people_config_c4_without_f2_and_f5_and_a_new_f1_band():
    cols = {m: np.linspace(1, 14, 14) for ms in calibrate.SPEC.values() for m in ms}
    cols.update({m: np.linspace(1, 14, 14) for m in calibrate.PEOPLE_C4})
    thesis = {"C1": {"F1_DistinctSocial": {"w": 0.25, "bom": "", "mf": {"type": "tri", "lo": 20.0, "mid": 80.0,
                                                                        "hi": 80.0, "invert": False}},
                     "F6_Fano": {"w": 0.10, "bom": "", "mf": {"type": "tri", "lo": 100.0, "mid": 1000.0,
                                                              "hi": 1000.0, "invert": False}}}}
    cfg = calibrate.build_people(pd.DataFrame(cols), "median-p90", "test", thesis)
    assert set(cfg) == {"C1", "C4", "_calibration"}
    assert list(cfg["C4"])[0] == "C4_F1_OnsetDelayFrom2200Min"
    assert not {"C4_F2_WakeAfter0400Min", "C4_F5_NocturnalMicroSessionCount0106"} & set(cfg["C4"])
    assert sum(s["w"] for s in cfg["C4"].values()) == pytest.approx(1.0)
    f1 = cfg["C1"]["F1_DistinctSocial"]
    assert f1["w"] == 0.25 and f1["mf"]["hi"] == 7.5 and f1["mf"]["mid"] < 7.5      # fewer networks is worse
    assert cfg["C1"]["F6_Fano"] == thesis["C1"]["F6_Fano"]                           # the rest of C1: the thesis's


def test_personas_scope_writes_the_reports_main_variant_per_persona(tmp_path):
    cols = {m: np.linspace(1, 28, 28) for ms in calibrate.SPEC.values() for m in ms}
    cols.update({m: np.linspace(1, 28, 28) for m in calibrate.PERSONA_C4})
    cols.update({m: np.linspace(0.1, 0.9, 28) for m in calibrate.CEILING_ONE})      # shares, at most 1
    df = pd.DataFrame(cols)
    df["phase"] = ["baseline"] * 14 + ["profile"] * 14
    for ds in ("gw_a", "gw_b"):
        df.to_csv(tmp_path / f"{ds}.daily.csv", index=False)
    files = calibrate.run(tmp_path, ["gw_a", "gw_b"], tmp_path / "out", "median-p90", "personas")
    assert [f.name for f in files] == ["gw_a.json", "gw_b.json"]
    cfg = json.loads(files[0].read_text())
    assert list(cfg["C4"]) == list(calibrate.PERSONA_C4) and cfg["core_symptoms"] == ["C1", "C2"]
    assert cfg["C4"]["C4_F1_OnsetDelayFrom2200Min"]["mf"]["mid"] < 14                 # baseline days only
    assert cfg["_calibration"]["source"] == "own baseline: gw_a" and cfg["C6"] and cfg["C2"]
    assert calibrate.default_out("personas", "median-p90").name == "fasl_config_personas"


def test_a_score_that_is_the_threshold_itself_counts():
    """Metrics beyond their full point have a membership of exactly 1 (Eq. 2 of the report), so weights that add up
    to θ reach it: Carl's C8 of 14.11. (.4 + .2) and Maria's C1 of 09.11. (.25 + .35)."""
    for folder in ("fasl_config_personas", "."):
        for path in (scoring.APP_DIR / folder).glob("*.json"):
            for crit, spec in scoring.load_config(path).items():
                for metric, s in (spec.items() if crit in scoring.CRIT_KEYS else ()):
                    ends = [abs(s["mf"][k]) for k in ("lo", "hi")]
                    assert all(e < 1e8 or e == calibrate.OPEN for e in ends), (path.name, metric)
    cfg = scoring.load_config(scoring.APP_DIR / "fasl_config_personas" / "gw_social_anxiety_a.json")
    day = {"C8_F2_DNSBurstRatePerHour": 11.17, "C8_F4_RepeatedQueryRatio60m": 0.9475, "C8_F8_MedianIKSsec": 0.000294}
    days = pd.DataFrame([{"Date": d, **day} for d in pd.date_range("2026-11-09", periods=14)])
    lk = scoring.likelihoods(days, cfg)
    assert lk["L_C8"].min() >= cfg["theta"] and scoring.gate(lk, cfg)["present"]["C8"]


def test_c9_flag_line_lists_hit_days_per_phase():
    df = _daily("C9_F1_CrisisLineHits", [0, 0, 0], [0, 2, 0, 1])
    line = compare.flag_line(df)
    assert "baseline 0 days" in line and "clinical 2 days (10.11., 12.11.)" in line
    assert "`C9_F1_CrisisLineHits`" in line


def test_c9_flag_follows_the_portal_rule():
    """Every measurable C9 metric counts, above mean + 2 SD of the baseline; C9_F4 (not measurable) never."""
    df = _daily("C9_F7_WillInsuranceDownloads", [1, 1, 1, 1], [1, 5, 0])
    df["C9_F4_SelfHarmForumVisits"] = 9.0
    line = compare.flag_line(df)
    assert "clinical 1 days (10.11.)" in line and "C9_F7" in line and "C9_F4" not in line


def test_per_persona_folder_with_a_missing_config(tmp_path, monkeypatch):
    """A persona without <dataset>.json is reported, not a crash; each persona's own calibration in its section."""
    exp = {"gw_a": {"baseline": "b", "profile": "p", "metrics": {}, "episode": "no"},
           "gw_b": {"baseline": "b", "profile": "p", "metrics": {}, "episode": "no"}}
    monkeypatch.setattr(compare, "load_expectations", lambda: exp)
    cols = {m: np.linspace(1, 28, 28) for ms in calibrate.SPEC.values() for m in ms}
    for ds in exp:
        df = pd.DataFrame(cols)
        df["Date"] = pd.date_range("2026-10-26", periods=28)
        df["phase"] = ["baseline"] * 14 + ["profile"] * 14
        df.to_csv(tmp_path / f"{ds}.daily.csv", index=False)
    cfg_dir = tmp_path / "cfg"
    calibrate.run(tmp_path, ["gw_b"], cfg_dir, "median-p90", "per-dataset")
    text = compare.report(tmp_path, cfg_dir, tmp_path / "r.md").read_text()
    assert "own baseline per persona" in text
    a, b = text.split("## gw_b")
    assert "No config for this persona (`gw_a.json`)" in a and "own baseline: gw_b" in b


def test_calibrate_default_out_does_not_depend_on_the_folder():
    from evaluation.daily import APP_DIR
    assert calibrate.default_out("pooled", "median-p90") == APP_DIR / "fasl_config_gateway.json"
    assert calibrate.default_out("per-dataset", "p90-sd").parts[-2:] == ("configs", "own-p90-sd")


def test_band_is_dropped_when_it_cannot_be_reached():
    zeros = pd.Series([0.0] * 12 + [5000.0, 9000.0])                   # median = p10 = 0, one outlier
    assert calibrate.band(zeros, -1, "median-p90", "C2_F6_ProductivityHits") is None
    share = pd.Series([0.6, 0.8, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0])  # p90 already at 1.0
    assert calibrate.band(share, +1, "p90-sd", "C4_F7_DaytimeIdleRatio0818") is None
    nights = pd.Series([0.0] * 12 + [1.0, 2.0])                       # 0 on most days, but it can rise
    assert calibrate.band(nights, +1, "median-p90", "C4_F5_NocturnalMicroSessionCount0106")["lo"] == 0.0
    low = pd.Series([1.0, 2, 3, 4, 5, 6, 7, 8, 9, 10])
    assert calibrate.band(low, -1, "p90-sd", "C2_F3_ChatSessionCount")["mid"] == 0.0   # clamped at the floor


def test_band_ignores_inf():
    x = pd.Series([1.0, 2, 3, 4, 5, 6, 7, 8, 9, np.inf])
    mf = calibrate.band(x, +1, "median-p90", "F4_DownUpRatio")
    assert mf is not None and mf["lo"] == 5.0
