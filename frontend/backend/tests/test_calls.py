"""Calls from the shape of the traffic (calls.py): a steady, balanced UDP flow for minutes is a call; streams,
uploads, chat bursts and short flows are not. The portal shows them as minutes on calls and counts them as use."""

from datetime import date

import pandas as pd

from cmn_frontend import assistant, calls
from cmn_frontend import observed as ob

DAY = date(2026, 12, 3)
PHONE = "10.42.0.21"


def flow(start, seconds, remote, rport, up=(12, 100), down=(12, 120), lport=50000, dev=PHONE, proto="UDP"):
    """Packets of one flow: per second `up` = (packets, bytes each) from the device, `down` to it."""
    t0 = pd.Timestamp(f"{DAY} {start}")
    rows = []
    for s in range(seconds):
        t = t0 + pd.Timedelta(seconds=s)
        for k in range(up[0]):
            rows.append((t + pd.Timedelta(milliseconds=k), proto, dev, remote, lport, rport, up[1]))
        for k in range(down[0]):
            rows.append((t + pd.Timedelta(milliseconds=500 + k), proto, remote, dev, rport, lport, down[1]))
    return rows


def frame(*flows, dns=()):
    rows = [r for f in flows for r in f]
    df = pd.DataFrame(rows, columns=["Timestamp", "Protocol", "Source IP", "Destination IP", "Source Port",
                                     "Destination Port", "Length"])
    df["IsDNS"] = False
    df["DNS_ANS_IPS"] = None
    df["DNS_ANS_NAME"] = None
    for name, ip in dns:      # a DNS answer: name -> address
        df.loc[len(df)] = [pd.Timestamp(f"{DAY} 00:00:01"), "UDP", "10.42.0.1", PHONE, 53, 40000, 120, True, ip, name]
    return df.sort_values("Timestamp", ignore_index=True)


def test_a_whatsapp_call_is_one_call_with_its_minutes_and_meta_as_service():
    df = frame(flow("20:10:00", 180, "157.240.17.62", 3478))
    got = calls.day_calls(df, DAY, {PHONE: "karla_phone"})
    assert got == [{"start": 20 * 60 + 10, "end": 20 * 60 + 12, "minutes": 3.0, "device": "karla_phone",
                    "service": "meta", "video": False}]


def test_games_and_vpns_with_a_calls_shape_are_no_calls():
    game = flow("01:00:00", 2400, "203.0.113.40", 7000, up=(30, 120), down=(30, 160))          # 40 min of gaming
    warp = flow("02:00:00", 900, "162.159.192.1", 2408, up=(40, 300), down=(40, 400))          # Cloudflare WARP
    forti = flow("03:00:00", 900, "198.51.100.7", 10443, up=(40, 300), down=(40, 400))
    l2tp = flow("04:00:00", 900, "157.240.17.62", 1701, up=(40, 300), down=(40, 400))          # a tunnel to a relay address
    assert calls.day_calls(frame(game, warp, forti, l2tp), DAY) == []


def test_two_unregistered_devices_keep_their_own_calls():
    a = flow("10:00:00", 600, "157.240.17.62", 3478, dev="10.42.0.50")
    b = flow("10:05:00", 900, "157.240.17.63", 3478, dev="10.42.0.51")
    got = calls.day_calls(frame(a, b), DAY)
    assert [(c["device"], c["minutes"]) for c in got] == [("10.42.0.50", 10.0), ("10.42.0.51", 15.0)]


def test_streams_uploads_chat_bursts_and_short_flows_are_no_calls():
    stream = flow("21:00:00", 300, "74.125.162.195", 443, up=(5, 80), down=(200, 1300))        # QUIC video
    upload = flow("22:00:00", 300, "142.251.173.207", 5000, up=(300, 1300), down=(4, 80))       # backup, not 443
    burst = flow("09:00:00", 300, "157.240.17.62", 3478, up=(12, 100), down=(12, 120))
    burst = [r for r in burst if r[0].second < 5]                                               # messages: 5 s a minute
    short = flow("10:00:00", 40, "157.240.17.62", 3478)                                         # under a minute
    vpn = flow("11:00:00", 300, "203.0.113.5", 51820)                                           # a VPN tunnel
    cgnat = flow("12:00:00", 300, "100.77.121.182", 65098)                                      # not a public address
    assert calls.day_calls(frame(stream, upload, burst, short, vpn, cgnat), DAY) == []


def test_audio_and_video_flows_and_a_relay_change_are_one_call():
    audio = flow("13:30:00", 600, "52.112.141.172", 3479)
    video = flow("13:30:00", 600, "52.112.141.172", 3478, up=(100, 800), down=(150, 1000), lport=50001)
    moved = flow("13:40:20", 120, "52.112.141.180", 3478, lport=50002)                          # 20 s later, other relay
    got = calls.day_calls(frame(audio, video, moved), DAY)
    assert len(got) == 1
    assert got[0]["service"] == "microsoft" and got[0]["video"] and got[0]["start"] == 13 * 60 + 30
    assert got[0]["end"] == 13 * 60 + 42 and got[0]["device"] == PHONE


def test_meta_relays_in_a_providers_network_are_known_from_the_days_dns_answers():
    df = frame(flow("14:26:00", 120, "193.135.148.225", 3478),
               dns=[("instagram.fach3-1.fna.fbcdn.net", "193.135.148.99")])
    assert calls.day_calls(df, DAY)[0]["service"] == "meta"
    assert calls.day_calls(frame(flow("14:26:00", 120, "193.135.148.225", 3478)), DAY)[0]["service"] == "other"
    # without the DNS answer and not on a STUN port it is no known relay, so no call
    assert calls.day_calls(frame(flow("14:26:00", 120, "193.135.148.225", 40000)), DAY) == []


def _days(call_minutes_per_day):
    days, acts = [], []
    for i, mins in enumerate(call_minutes_per_day):
        total = [0] * ob.BINS_PER_DAY
        for b in range(8 * 12, 22 * 12):
            total[b] = 200
        days.append({"date": f"2026-11-{i + 1:02d}", "phase": "baseline" if i < 10 else "current",
                     "complete": True, "packets_kept": 1000, "metrics": {}})
        act = {"total": total}
        if mins is not None:
            act["calls"] = ([{"start": 3 * 60, "end": 3 * 60 + mins - 1, "minutes": float(mins), "device": "p",
                              "service": "meta", "video": False}] if mins else [])
        acts.append(act)
    return days, acts


def test_minutes_on_calls_per_day_and_a_night_call_counts_as_use():
    days, acts = _days([0] * 9 + [20, None])
    ob.build(days, acts, {})
    assert days[0]["observed"]["call_minutes"] == 0.0 and days[0]["observed"]["calls"] == []
    o = days[9]["observed"]
    assert o["call_minutes"] == 20.0 and o["calls"] == [{"start": 180, "minutes": 20.0, "video": False}]
    assert o["night_minutes"] == 20.0                     # 03:00-03:19 had no other traffic: the call is use
    assert days[10]["observed"]["call_minutes"] is None   # a record from before the detection: not "no calls"


def test_calls_are_never_compared_with_a_reference_group():
    days, _ = _days([0] * 3)
    for d in days:
        d["observed"] = {"call_minutes": 0.0, "chat_sessions": 3.0}
    vals = ob.track_values(days, lambda d: True)
    assert "call_minutes" not in vals and vals["chat_sessions"] == [3.0] * 3


def test_less_time_on_calls_is_a_risk_only_once_the_care_plan_switches_it_on():
    days, acts = _days([30, 0, 25, 35, 0, 30, 20, 40, 30, 25] + [0] * 7)
    out = ob.build(days, acts, {})
    track = next(t for t in out["tracks"] if t["key"] == "call_minutes")
    assert track["risk"] == [-1] and track["label"] == "Calls"
    assert "fewer_calls" not in {f["id"] for f in out["flags"]} and not out["focus"]["fewer_calls"]["enabled"]
    days, acts = _days([30, 0, 25, 35, 0, 30, 20, 40, 30, 25] + [0] * 7)
    out = ob.build(days, acts, {}, focus={"fewer_calls": {"enabled": True}})
    assert "fewer_calls" in {f["id"] for f in out["flags"]}


def test_the_care_plan_keeps_a_risk_that_is_off_by_default_off_unless_it_says_on():
    from cmn_frontend import care
    assert set(care.OFF_BY_DEFAULT) == ob.RISKS_OFF_BY_DEFAULT
    ids = [r.id for r in ob.RISKS]
    plan = care.clean_clinical({"focus": {"fewer_calls": {"sensitivity": "strict"}, "fewer_chats": {}}}, ids, [])
    assert not plan["focus"]["fewer_calls"]["enabled"] and plan["focus"]["fewer_chats"]["enabled"]


def test_the_assistant_gets_minutes_on_calls_and_the_number_of_calls():
    days, acts = _days([0] * 9 + [20])
    obs = ob.build(days, acts, {})
    ctx = assistant.observed_context(days, obs, person_view=True)
    assert ctx["days"]["2026-11-10"]["minutes_on_calls"] == 20.0 and ctx["days"]["2026-11-10"]["calls"] == 1
    assert ctx["days"]["2026-11-01"]["minutes_on_calls"] == 0.0 and ctx["days"]["2026-11-01"]["calls"] == 0


def test_the_criteria_timing_sees_a_night_call_as_use_like_the_portal():
    from cmn_frontend import daily
    n = 24 * 60 // daily._ACTIVITY_BIN_MIN
    bins = {"orgs_devices": {"karla_laptop": [0] * n, "karla_phone": [9 if 96 <= b < 264 else 0 for b in range(n)]},
            "calls": [{"start": 60, "end": 99, "minutes": 40.0, "device": "karla_phone", "service": "meta",
                       "video": False},
                      {"start": 120, "end": 124, "minutes": 5.0, "device": "karla_laptop", "service": "microsoft",
                       "video": False}]}
    opts = daily.InUseOptions(cutoff=8, timing_from_use=True, night_isolated=("karla_laptop",))
    active = daily.active_slots(bins, opts)
    assert active["karla_phone"][12:20].all() and not active["karla_phone"][20:96].any()   # 01:00-01:40, then quiet
    assert active["karla_laptop"][24]       # a lone night slot of the laptop rule, but a call: still use


def test_calls_are_found_before_the_background_and_criteria_filters():
    from cmn_frontend import daily
    raw = frame(flow("22:00:00", 300, "17.250.80.5", 3478, dev=PHONE),
                dns=[("relay.icloud.com", "17.250.80.5")])        # an Apple name the criteria filter removes
    got = daily.day_calls(raw, DAY, {PHONE: "karla_phone"}, [PHONE])
    assert [(c["device"], c["service"], c["minutes"]) for c in got] == [("karla_phone", "apple", 5.0)]
    assert daily.day_calls(raw, DAY, {PHONE: "karla_phone"}, ["10.42.0.99"]) == []      # another person's device


def test_more_time_on_calls_stays_a_change_while_the_risk_is_off():
    days, acts = _days([0] * 10 + [30] * 7)
    out = ob.build(days, acts, {})
    ids = {f["id"] for f in out["flags"]}
    assert "change_fewer_calls" in ids and "fewer_calls" not in ids
    assert any(i["track"] == "call_minutes" for b in out["better_days"] for i in b["items"])


def test_only_possible_call_packets_are_kept_for_the_detection():
    """QUIC video, service ports and local traffic never enter the per-packet work (review of PR 80)."""
    df = frame(flow("21:00:00", 5, "74.125.162.195", 443), flow("21:00:00", 5, "203.0.113.5", 51820),
               flow("21:00:00", 5, "10.42.0.1", 5000), flow("21:00:00", 5, "157.240.17.62", 3478),
               dns=[("g.whatsapp.net", "157.240.17.60"), ("www.example.org", "93.184.216.34")])
    kept = calls.candidate_rows(df)
    assert set(kept.loc[~kept["IsDNS"], "Destination IP"]) | set(kept.loc[~kept["IsDNS"], "Source IP"]) == \
        {PHONE, "157.240.17.62"}
    assert list(kept.loc[kept["IsDNS"], "DNS_ANS_NAME"]) == ["g.whatsapp.net"]
