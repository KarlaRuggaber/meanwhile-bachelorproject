"""Scoring rules for "in use" against labelled use (inuse_eval.py): features, labels, scores, and the
criteria with and without the phone's background (solutions 1, 2 and 4 of the review of PR 47)."""

from datetime import date

import numpy as np
import pandas as pd

from cmn_frontend import daily
from cmn_frontend import inuse_eval as ev
from cmn_frontend.settings import load_settings

DAY = date(2026, 11, 29)
PHONE, GW = "10.42.2.21", "10.42.2.1"


def _row(t, src, dst, host, dns=False, length=100, sport=50000, dport=443):
    return {"Timestamp": pd.Timestamp(f"2026-11-29 {t}"), "Source IP": src, "Destination IP": dst,
            "Source Port": sport, "Destination Port": dport, "IsDNS": dns, "ResolvedHost": host,
            "Length": length, "DNS_ANS_NAME": None, "DNS_ANS_IPS": None}


def test_slot_features():
    rows = [_row("03:00:00", PHONE, GW, h, dns=True, dport=53) for h in ["a.example.com", "b.example.org"]]
    rows += [_row("03:00:01", "8.8.4.4", PHONE, "a.example.com", length=1500)] * 4     # 4 packets down
    rows += [_row("03:00:02", PHONE, "8.8.4.5", "imap.gmail.com")] * 10                # sync: not counted
    rows += [_row("03:00:03", PHONE, "8.8.4.6", None)] * 3                             # no hostname
    f = ev.slot_features(pd.DataFrame(rows), DAY, [PHONE]).set_index("slot").loc[36]
    assert f["device"] == PHONE and f["packets"] == 19
    assert f["counted_packets"] == 4 and f["unknown_packets"] == 3
    assert f["orgs"] == 1 and f["orgs_min3"] == 1 and f["orgs_dns"] == 2
    assert f["top_org_packets"] == 4 and f["top_org_down"] == 6000


def test_features_leave_out_the_persons_own_hosts(monkeypatch):
    """`features --exclude` must reach the count: a person's calibrated hosts (an awake MacBook's
    WhatsApp, Spotify, GitHub pollers) do not count in the portal either."""
    from types import SimpleNamespace

    from cmn_frontend import partitions, settings
    rows = [_row("03:00:01", PHONE, "8.8.4.4", "a.example.com"), _row("03:00:02", PHONE, "8.8.4.5", "alive.github.com")]
    monkeypatch.setattr(settings, "load_settings", lambda: SimpleNamespace(app_dir=None, processed_dir=None))
    monkeypatch.setattr(partitions, "partitions_by_day", lambda *_: {DAY: ["x.parquet"]})
    monkeypatch.setattr(daily, "load_metric_code", lambda *_: None)
    monkeypatch.setattr(daily, "read_traffic", lambda *_: pd.DataFrame(rows))
    monkeypatch.setattr(daily, "prepare_day", lambda df, *_: df)
    f = ev.features("gw_test", DAY, DAY, [PHONE], ["alive.github.com"]).set_index("slot").loc[36]
    assert f["orgs"] == 1
    assert ev.features("gw_test", DAY, DAY, [PHONE]).set_index("slot").loc[36]["orgs"] == 2


def test_interval_labels():
    grid = ev.grid_of(["2026-11-29"])
    iv = pd.DataFrame({"start": ["2026-11-29 21:00", "2026-11-29 21:00"], "end": ["2026-11-29 21:30", "2026-11-29 21:10:30"],
                       "label": ["idle", "whatsapp"]})
    lab = ev.interval_labels(iv, grid)
    assert lab[("2026-11-29", 252)] == "whatsapp" and lab[("2026-11-29", 253)] == "whatsapp"
    assert lab[("2026-11-29", 254)] == "idle"            # 30 s into 21:10-21:15 is less than a minute
    assert len(lab) == 6 and ("2026-11-29", 251) not in lab.index
    rest = ev.interval_labels(iv, grid, rest_idle=True)
    assert len(rest) == 288 and rest[("2026-11-29", 0)] == "idle"


def _feat(orgs_by_slot, packets=300):
    return pd.DataFrame([{"date": "2026-11-29", "device": PHONE, "slot": s, "packets": packets,
                          "counted_packets": 50, "unknown_packets": 0, "orgs": o, "orgs_min3": o, "orgs_dns": o + 3,
                          "top_org_packets": 40, "top_org_down": 1000} for s, o in orgs_by_slot.items()])


def test_score_slots_finds_the_separating_rule_and_reports_what_it_misses():
    # background in every slot (300 packets, 2 organisations); browsing 07:00-07:30 (12 organisations);
    # a chat 22:00-22:20 (3 organisations)
    orgs = {s: 2 for s in range(288)}
    orgs.update({s: 12 for s in range(84, 90)})
    orgs.update({s: 3 for s in range(264, 268)})
    labels = ev.interval_labels(pd.DataFrame({
        "start": ["2026-11-29 07:00", "2026-11-29 22:00"], "end": ["2026-11-29 07:30", "2026-11-29 22:20"],
        "label": ["browse", "chat"]}), ev.grid_of(["2026-11-29"]), rest_idle=True)
    scores = ev.score_slots(_feat(orgs), labels).set_index("rule")
    assert scores.loc["packets >= 50", "precision"] < 0.05 and scores.loc["packets >= 50", "recall"] == 1
    assert scores.loc["orgs >= 3", "f1"] == 1.0
    assert scores.loc["orgs >= 8", "recall chat"] == 0 and scores.loc["orgs >= 8", "recall browse"] == 1
    best = ev.best_per_family(scores.reset_index())
    assert best.set_index("family").loc["organisations (portal)", "rule"] == "orgs >= 3"
    assert "Recall per kind of use" in ev.report(scores.reset_index())


def test_score_hours_against_screen_time():
    orgs = {s: 2 for s in range(288)}
    orgs.update({s: 12 for s in range(84, 90)})                       # 30 min in use at 07:00
    minutes = pd.Series({("2026-11-29", h): (25.0 if h == 7 else 0.0) for h in range(24)})
    scores = ev.score_hours(_feat(orgs), minutes).set_index("rule")
    assert scores.loc["orgs >= 8", "f1"] == 1.0 and scores.loc["orgs >= 8", "minutes_mae"] == 5 / 24
    assert scores.loc["packets >= 50", "false_alarm_hours"] == 23


def test_criteria_filter_removes_the_phones_night_sync(tmp_path):
    code = daily.load_metric_code(load_settings().app_dir)
    rows = [{"Timestamp": pd.Timestamp("2026-11-29 01:00"), "Source IP": GW, "Destination IP": PHONE,
             "Source Port": 53, "Destination Port": 50000, "Protocol": "UDP", "Length": 120, "IsDNS": True,
             "DNS_QNAME": None, "DNS_ANS_NAME": "imap.gmail.com", "DNS_ANS_IPS": "142.250.1.1"},
            {"Timestamp": pd.Timestamp("2026-11-29 09:00"), "Source IP": GW, "Destination IP": PHONE,
             "Source Port": 53, "Destination Port": 50000, "Protocol": "UDP", "Length": 120, "IsDNS": True,
             "DNS_QNAME": None, "DNS_ANS_NAME": "www.nzz.ch", "DNS_ANS_IPS": "151.101.66.114"}]
    for m in range(0, 300, 2):                                       # IMAP polling 01:00-06:00
        rows.append({"Timestamp": pd.Timestamp("2026-11-29 01:00") + pd.Timedelta(minutes=m), "Source IP": PHONE,
                     "Destination IP": "142.250.1.1", "Source Port": 50001, "Destination Port": 993,
                     "Protocol": "TCP", "Length": 400, "IsDNS": False, "DNS_QNAME": None, "DNS_ANS_NAME": None,
                     "DNS_ANS_IPS": None})
    for m in range(60):                                              # reading the news 09:00-10:00
        rows.append({"Timestamp": pd.Timestamp("2026-11-29 09:00") + pd.Timedelta(minutes=m), "Source IP": PHONE,
                     "Destination IP": "151.101.66.114", "Source Port": 50002, "Destination Port": 443,
                     "Protocol": "TCP", "Length": 1200, "IsDNS": False, "DNS_QNAME": None, "DNS_ANS_NAME": None,
                     "DNS_ANS_IPS": None})
    out = ev.criteria_diff(pd.DataFrame(rows), DAY, code, [PHONE]).set_index("version")
    assert out.loc["without filter", "n_night_packets_today"] > 100
    assert out.loc["with criteria filter", "n_night_packets_today"] == 0
    assert out.loc["with criteria filter", "n_total_packets_today"] >= 60      # the news stays
    assert np.isfinite(out.loc["with criteria filter", "LongestInactivityHours"])


def test_templates_in_process_parse():
    from cmn_frontend.settings import REPO_ROOT
    folder = REPO_ROOT / "process" / "inuse"
    iv = pd.read_csv(folder / "apptest.template.csv")
    lab = ev.interval_labels(iv, ev.grid_of(["2026-12-01"]))
    assert (lab == "idle").sum() > 20 and {"whatsapp_call", "phone_check", "facetime_call"} <= set(lab)
    assert lab[("2026-12-01", (23 * 60 + 20) // 5)] == "phone_check"          # one minute is enough
    minutes = ev.screen_time_hours(folder / "screentime.template.csv")
    assert minutes[("2026-11-29", 5)] == 6
