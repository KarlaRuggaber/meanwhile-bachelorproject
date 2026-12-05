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
    assert got[0]["end"] == 13 * 60 + 42 and got[0]["device"] == "device"


def test_meta_relays_in_a_providers_network_are_known_from_the_days_dns_answers():
    df = frame(flow("14:26:00", 120, "193.135.148.225", 3478),
               dns=[("instagram.fach3-1.fna.fbcdn.net", "193.135.148.99")])
    assert calls.day_calls(df, DAY)[0]["service"] == "meta"
    assert calls.day_calls(frame(flow("14:26:00", 120, "193.135.148.225", 3478)), DAY)[0]["service"] == "other"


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


def test_more_time_on_calls_is_a_change_and_less_a_risk():
    days, acts = _days([30, 0, 25, 35, 0, 30, 20, 40, 30, 25] + [0] * 7)
    out = ob.build(days, acts, {})
    track = next(t for t in out["tracks"] if t["key"] == "call_minutes")
    assert track["risk"] == [-1] and track["label"] == "Calls"
    assert "fewer_calls" in {f["id"] for f in out["flags"]}


def test_the_assistant_gets_minutes_on_calls_and_the_number_of_calls():
    days, acts = _days([0] * 9 + [20])
    obs = ob.build(days, acts, {})
    ctx = assistant.observed_context(days, obs, person_view=True)
    assert ctx["days"]["2026-11-10"]["minutes_on_calls"] == 20.0 and ctx["days"]["2026-11-10"]["calls"] == 1
    assert ctx["days"]["2026-11-01"]["minutes_on_calls"] == 0.0 and ctx["days"]["2026-11-01"]["calls"] is None
