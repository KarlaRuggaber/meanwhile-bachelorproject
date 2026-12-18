"""The criteria's timing features of real people from the in-use slots (daily.TIMING_FEATURES):
a phone that syncs all night shows a night in the sleep criteria too, content features unchanged."""

import math
from datetime import date, datetime, timedelta

import pandas as pd

from cmn_frontend import daily
from cmn_frontend.settings import load_settings
from cmn_frontend.store import history_frame

DAY = date(2026, 11, 30)
PHONE, GW = "10.42.2.22", "10.42.2.1"
SITES = [f"www.site{i}.example{i}.com" for i in range(8)]


def _dns(t, name, ip):
    return {"Timestamp": t, "Protocol": "UDP", "Source IP": GW, "Destination IP": PHONE, "Source Port": 53,
            "Destination Port": 50000, "Length": 120, "IsDNS": True, "DNS_QNAME": None, "DNS_ANS_NAME": name,
            "DNS_ANS_IPS": ip}


def _pkt(t, ip, n=1, length=600):
    return [{"Timestamp": t, "Protocol": "TCP", "Source IP": PHONE, "Destination IP": ip, "Source Port": 50001,
             "Destination Port": 443, "Length": length, "IsDNS": False, "DNS_QNAME": None, "DNS_ANS_NAME": None,
             "DNS_ANS_IPS": None}] * n


def _day_file(tmp_path):
    """IMAP polling every 2 minutes around the clock; real use (8 sites) 00:10-00:20, 09:00-10:00 and
    22:00-22:30."""
    t0 = datetime.combine(DAY, datetime.min.time())
    rows = [_dns(t0, "imap.gmail.com", "142.250.1.1")] + [_dns(t0, h, f"9.9.9.{i + 1}") for i, h in enumerate(SITES)]
    for m in range(1, 24 * 60, 2):
        rows += _pkt(t0 + timedelta(minutes=m), "142.250.1.1", 3, 200)
    for start, end in ((10, 20), (9 * 60, 10 * 60), (22 * 60, 22 * 60 + 30)):
        for m in range(start, end):
            for i in range(len(SITES)):
                rows += _pkt(t0 + timedelta(minutes=m, seconds=5 * i), f"9.9.9.{i + 1}", 2, 1200)
    p = tmp_path / "gw_test_real__20261130_0000.parquet"
    pd.DataFrame(rows).to_parquet(p, index=False)
    return [p]


def test_timing_features_come_from_the_slots_in_use(tmp_path):
    code = daily.load_metric_code(load_settings().app_dir)
    files = _day_file(tmp_path)
    names = {PHONE: "phone"}
    plain = daily.compute_day(files, DAY, history_frame([]), code, names, [PHONE])
    opts = daily.InUseOptions.of({"rule": "orgs", "cutoff": 6})
    assert opts.timing_from_use
    used = daily.compute_day(files, DAY, history_frame([]), code, names, [PHONE], opts)
    a, b = plain["metrics"], used["metrics"]
    # all traffic: polling every 2 minutes, so no idle stretch and activity all night
    assert a["LongestInactivityHours"] < 0.1 and a["ActiveNightMinutes"] >= 150
    # in-use slots: idle from 10:00 to 22:00, ten minutes of use at night, asleep after 00:20
    assert 11.9 < b["LongestInactivityHours"] < 12.1 and b["ActiveNightMinutes"] == 10
    # all traffic: no pause of 30 minutes at night (the thesis took 04:59 -> 22:00 of the same day, B3)
    assert a["C4_F1_OnsetDelayFrom2200Min"] is None and a["C4_F2_WakeAfter0400Min"] is None   # NaN in the record
    assert 135 <= b["C4_F1_OnsetDelayFrom2200Min"] <= 145         # in use: asleep at 00:20
    assert 300 <= b["C4_F2_WakeAfter0400Min"] <= 301              # ... and awake at 09:00
    assert a["C6_F8_FirstActivityMin"] < 245 and 540 <= b["C6_F8_FirstActivityMin"] <= 541   # 04:0x vs 09:00
    assert a["C4_F7_DaytimeIdleRatio0818"] < 0.6 and b["C4_F7_DaytimeIdleRatio0818"] > 0.85
    # what was used is counted on all traffic, unchanged
    for k in ("C2_F1_UniqueSLD", "n_total_packets_today", "up_bytes_today"):
        assert a[k] == b[k], k
    assert used["timing_from_use"]["cutoff"] == 6 and 0 < used["timing_from_use"]["packets"] < used["packets_kept"]
    assert "timing_from_use" not in plain


def test_timing_needs_the_organisation_rule_and_a_cutoff():
    assert not daily.InUseOptions.of({"rule": "orgs"}).timing_from_use               # cutoff from the default only
    assert not daily.InUseOptions.of({"rule": "packets", "cutoff": 6}).timing_from_use
    assert not daily.InUseOptions.of({"rule": "orgs", "cutoff": 6, "timing_from_use": False}).timing_from_use
    on = daily.InUseOptions.of({"rule": "orgs", "cutoff": 6, "device_cutoffs": {"laptop": 8}})
    assert on.device_cutoffs == (("laptop", 8),)
    # a changed cutoff recomputes the days (their timing features depend on it)
    assert on.signature() != daily.InUseOptions.of({"rule": "orgs", "cutoff": 7, "device_cutoffs": {"laptop": 8}}).signature()
    assert daily.InUseOptions.of({"exclude": ["a.example.org"]}).signature() == \
        daily.InUseOptions.of({"rule": "orgs", "exclude": ["a.example.org"]}).signature()


def test_each_device_keeps_only_its_own_slots_in_use():
    t0 = datetime.combine(DAY, datetime.min.time())
    df = pd.DataFrame(_pkt(t0 + timedelta(hours=1), "9.9.9.1", 2) +
                      [{**r, "Source IP": "10.42.2.30"} for r in _pkt(t0 + timedelta(hours=1, minutes=1), "9.9.9.2", 3)])
    zeros = [0] * 288
    phone = list(zeros)
    phone[12] = 9                                             # the phone in use at 01:00
    bins = {"orgs_devices": {"phone": phone, "laptop": list(zeros)}}
    opts = daily.InUseOptions.of({"rule": "orgs", "cutoff": 6})
    keep = daily.in_use_rows(df, DAY, bins, {PHONE: "phone", "10.42.2.30": "laptop"}, opts)
    assert keep.tolist() == [True, True, False, False, False]  # the laptop's background in that slot goes
    dc = daily.InUseOptions.of({"rule": "orgs", "cutoff": 6, "device_cutoffs": {"phone": 10}})
    assert not daily.in_use_rows(df, DAY, bins, {PHONE: "phone", "10.42.2.30": "laptop"}, dc).any()


def _use_file(tmp_path, day, hhmm, minutes):
    """Use of 8 sites every minute for `minutes` from hhmm, in a partition named after its start."""
    t0 = datetime.combine(day, datetime.min.time()) + timedelta(hours=int(hhmm[:2]), minutes=int(hhmm[2:]))
    rows = [_dns(t0, h, f"9.9.9.{i + 1}") for i, h in enumerate(SITES)]
    for m in range(minutes):
        rows += [r for i in range(len(SITES)) for r in _pkt(t0 + timedelta(minutes=m, seconds=5 * i), f"9.9.9.{i + 1}")]
    p = tmp_path / f"gw_test_real__{day:%Y%m%d}_{hhmm}.parquet"
    pd.DataFrame(rows).to_parquet(p, index=False, coerce_timestamps="us")   # as the ingest writes them
    return p


def test_the_night_window_starts_the_evening_before(tmp_path):
    code = daily.load_metric_code(load_settings().app_dir)
    prev_day = DAY - timedelta(days=1)
    prev = [_use_file(tmp_path, prev_day, "2000", 30), _use_file(tmp_path, prev_day, "2300", 30)]
    files = [_use_file(tmp_path, DAY, "0730", 60)]
    assert daily.prev_evening_files(prev) == prev[1:]                 # only partitions from 22:00
    names = {PHONE: "phone"}
    alone = daily.compute_day(files, DAY, history_frame([]), code, names, [PHONE])["metrics"]
    both = daily.compute_day(files, DAY, history_frame([]), code, names, [PHONE],
                             prev_files=daily.prev_evening_files(prev))["metrics"]
    assert alone["C4_F1_OnsetDelayFrom2200Min"] is None               # quiet since 00:00 at least: onset unknown
    assert 89 <= both["C4_F1_OnsetDelayFrom2200Min"] <= 90             # asleep at 23:29
    assert alone["C4_F2_WakeAfter0400Min"] == both["C4_F2_WakeAfter0400Min"] == 210.0   # awake at 07:30


def _call_file(tmp_path, day, hhmm, minutes, relay="157.240.17.62", port=3478):
    """A WhatsApp-like call of `minutes` from hhmm: UDP to a Meta relay on `port`, 12 packets a second each way."""
    t0 = datetime.combine(day, datetime.min.time()) + timedelta(hours=int(hhmm[:2]), minutes=int(hhmm[2:]))
    rows = []
    for s in range(minutes * 60):
        t = t0 + timedelta(seconds=s)
        for k in range(12):
            base = {"Protocol": "UDP", "IsDNS": False, "DNS_QNAME": None, "DNS_ANS_NAME": None, "DNS_ANS_IPS": None}
            rows.append({**base, "Timestamp": t + timedelta(milliseconds=k), "Source IP": PHONE,
                         "Destination IP": relay, "Source Port": 50010, "Destination Port": port, "Length": 100})
            rows.append({**base, "Timestamp": t + timedelta(milliseconds=500 + k), "Source IP": relay,
                         "Destination IP": PHONE, "Source Port": port, "Destination Port": 50010, "Length": 120})
    p = tmp_path / f"gw_test_real__{day:%Y%m%d}_{hhmm}.parquet"
    pd.DataFrame(rows).to_parquet(p, index=False)
    return p


def test_a_call_the_evening_before_is_use_for_the_night_window(tmp_path):
    """Use until 22:30, then a call 23:00-23:50 (a relay without a hostname): the criteria's onset is after the call,
    as the portal's went-quiet time."""
    code = daily.load_metric_code(load_settings().app_dir)
    prev_day = DAY - timedelta(days=1)
    prev = [_use_file(tmp_path, prev_day, "2200", 30), _call_file(tmp_path, prev_day, "2300", 50)]
    files = [_use_file(tmp_path, DAY, "0730", 60)]
    opts = daily.InUseOptions.of({"rule": "orgs", "cutoff": 6})
    rec = daily.compute_day(files, DAY, history_frame([]), code, {PHONE: "phone"}, [PHONE], opts,
                            prev_files=daily.prev_evening_files(prev))
    assert 109 <= rec["metrics"]["C4_F1_OnsetDelayFrom2200Min"] <= 110      # quiet from 23:49/23:50, not from 22:29


def test_a_facetime_call_the_filters_remove_still_ends_the_evening(tmp_path):
    """A call to an Apple relay whose address has an apple.com name in the day's DNS (FaceTime): the criteria filter
    removes its packets, yet the criteria's onset is after the call, as the portal's went-quiet time (review of PR 80);
    the code before gives 29.6 (asleep at 22:29)."""
    code = daily.load_metric_code(load_settings().app_dir)
    prev_day = DAY - timedelta(days=1)
    relay = "17.250.80.5"
    call = _call_file(tmp_path, prev_day, "2300", 50, relay=relay)
    rows = pd.read_parquet(call)
    t0 = datetime.combine(prev_day, datetime.min.time()) + timedelta(hours=22, minutes=59)
    pd.concat([pd.DataFrame([_dns(t0, "relay.apple.com", relay)]), rows]).to_parquet(call, index=False)
    prev = [_use_file(tmp_path, prev_day, "2200", 30), call]
    files = [_use_file(tmp_path, DAY, "0730", 60)]
    opts = daily.InUseOptions.of({"rule": "orgs", "cutoff": 6, "criteria_filter": True})
    rec = daily.compute_day(files, DAY, history_frame([]), code, {PHONE: "phone"}, [PHONE], opts,
                            prev_files=daily.prev_evening_files(prev))
    assert 109 <= rec["metrics"]["C4_F1_OnsetDelayFrom2200Min"] <= 110


def test_an_evening_call_to_a_relay_known_only_from_dns_before_2200_ends_the_evening(tmp_path):
    """A WhatsApp name resolved to 193.135.148.99 at 21:40, then a call 22:30-23:20 to 193.135.148.225 on a
    non-STUN port: only the whole day's DNS makes it a Meta relay. The day before's record has the call, and the
    night window takes it from there (review of PR 80); found on the evening's partitions alone it is missed."""
    code = daily.load_metric_code(load_settings().app_dir)
    prev_day = DAY - timedelta(days=1)
    t0 = datetime.combine(prev_day, datetime.min.time()) + timedelta(hours=21, minutes=40)
    dns = tmp_path / f"gw_test_real__{prev_day:%Y%m%d}_2100.parquet"
    pd.DataFrame([_dns(t0, "g.whatsapp.net", "193.135.148.99")]).to_parquet(dns, index=False)
    prev = [dns, _use_file(tmp_path, prev_day, "2200", 30),
            _call_file(tmp_path, prev_day, "2230", 50, relay="193.135.148.225", port=40000)]
    files = [_use_file(tmp_path, DAY, "0730", 60)]
    opts = daily.InUseOptions.of({"rule": "orgs", "cutoff": 6})
    names = {PHONE: "phone"}
    before = daily.compute_day(prev, prev_day, history_frame([]), code, names, [PHONE], opts)
    assert [(c["start"], c["service"]) for c in before["activity"]["calls"]] == [(22 * 60 + 30, "meta")]
    evening = daily.prev_evening_files(prev)
    assert dns not in evening
    rec = daily.compute_day(files, DAY, history_frame([]), code, names, [PHONE], opts, prev_files=evening,
                            prev_calls=before["activity"]["calls"])
    assert 79 <= rec["metrics"]["C4_F1_OnsetDelayFrom2200Min"] <= 80        # quiet from 23:19/23:20
    alone = daily.compute_day(files, DAY, history_frame([]), code, names, [PHONE], opts, prev_files=evening)
    assert alone["metrics"]["C4_F1_OnsetDelayFrom2200Min"] < 31              # without it: asleep at 22:29
