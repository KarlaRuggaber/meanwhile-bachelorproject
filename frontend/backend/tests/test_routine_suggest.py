"""Weekly-plan suggestions from the person's own days (routine_suggest.py)."""

from datetime import date, timedelta

from cmn_frontend import routine_suggest as rs

TODAY = date(2026, 12, 1)            # a Tuesday
BINS = 288


def _bins(spans: list[tuple[str, str]], n: int = 20) -> list[int]:
    out = [0] * BINS
    for a, b in spans:
        lo = (int(a[:2]) * 60 + int(a[3:])) // 5
        hi = (int(b[:2]) * 60 + int(b[3:])) // 5
        for i in range(lo, hi):
            out[i] = n
    return out


def _day(d: date, quiet_start: int, quiet_end: int, away: tuple[str, str] | None = None) -> dict:
    """A day of a phone with background traffic all day: on the VPN while away, else at home."""
    vpn = _bins([away]) if away else [0] * BINS
    total = [20] * BINS
    return {"date": d.isoformat(), "complete": True,
            "observed": {"has_data": True, "quiet_start": quiet_start, "quiet_end": quiet_end},
            "activity": {"bin_minutes": 5, "devices": {"anna_phone": total}, "devices_vpn": {"anna_phone": vpn}}}


def _weeks(**kw) -> list[dict]:
    """The last 28 days: school Mon–Fri 08:30–17:15 (Wednesdays at home), bed at 00:45 before school days."""
    out = []
    for i in range(28, 0, -1):
        d = TODAY - timedelta(days=i)
        school = d.weekday() < 5 and d.weekday() != 2
        out.append(_day(d, 45 if d.weekday() < 5 else 90, 420 if d.weekday() < 5 else 600,
                        ("08:30", "17:15") if school else None))
    return out


ROUTINE = {"week": {d: {"am": "away", "pm": "away"} for d in ("mon", "tue", "wed", "thu", "fri")}
           | {d: {"am": "free", "pm": "free"} for d in ("sat", "sun")},
           "away_from": "08:00", "away_to": "16:00", "bedtime": "22:30", "wake": "07:00",
           "bedtime_free": "01:30", "wake_free": None, "devices": [], "note": ""}
PHONE = [{"ip": "10.42.0.21", "label": "anna_phone"}, {"ip": "10.42.2.21", "label": "anna_phone"}]


def by_id(out: dict) -> dict:
    return {s["id"]: s for s in out["suggestions"]}


def test_times_from_the_quiet_window_only_when_clearly_different():
    out = by_id(rs.suggest(_weeks(), ROUTINE, [], PHONE, today=TODAY))
    # Wednesday counts as a work day by the plan: 20 nights before school or work days at 00:45
    assert out["bedtime"]["proposed"] == "00:45" and out["bedtime"]["current"] == "22:30" and out["bedtime"]["n"] == 20
    assert "not sleep" in out["bedtime"]["text"]
    assert "wake" not in out                          # 07:00 as planned
    assert "bedtime_free" not in out                  # 01:30 as planned
    assert out["wake_free"]["proposed"] == "10:00" and out["wake_free"]["current"] is None


def test_week_halves_from_home_network_vs_vpn():
    out = by_id(rs.suggest(_weeks(), ROUTINE, [], PHONE, today=TODAY))
    # Wednesdays: the phone stayed on the home network, the plan says away
    assert out["week.wed.am"]["proposed"] == "home" and out["week.wed.pm"]["proposed"] == "home"
    assert "4 of 4 Wednesday mornings" in out["week.wed.am"]["text"] and "look the same" in out["week.wed.am"]["text"]
    assert not any(k.startswith("week.mon") or k.startswith("week.sat") for k in out)
    # leaving and coming back on away days (Wednesdays have no absence and are skipped)
    assert out["away_from"]["proposed"] == "08:30" and out["away_to"]["proposed"] == "17:15"


def test_a_planned_free_saturday_spent_away_is_proposed_as_away():
    days = _weeks()
    for d in days:
        if date.fromisoformat(d["date"]).weekday() == 5:
            d["activity"]["devices_vpn"]["anna_phone"] = _bins([("09:00", "18:00")])
    out = by_id(rs.suggest(days, ROUTINE, [], PHONE, today=TODAY))
    assert out["week.sat.am"]["proposed"] == "away" and out["week.sat.pm"]["proposed"] == "away"


def test_no_week_suggestions_for_a_phone_only_seen_over_the_vpn():
    days = _weeks()
    for d in days:
        d["activity"]["devices_vpn"]["anna_phone"] = [20] * BINS
    out = rs.suggest(days, ROUTINE, [], PHONE, today=TODAY)
    assert not any(s["field"] in ("week", "away_from", "away_to") for s in out["suggestions"])
    assert any("only over mobile data" in n for n in out["notes"])
    assert any(s["id"] == "bedtime" for s in out["suggestions"])        # times still work


def test_sparse_or_missing_phone_gives_a_note_not_a_guess():
    days = _weeks()
    for d in days:
        d["activity"]["devices"]["anna_phone"] = _bins([("19:00", "23:00")])
        d["activity"]["devices_vpn"]["anna_phone"] = [0] * BINS
    out = rs.suggest(days, ROUTINE, [], PHONE, today=TODAY)
    assert any("too sparse" in n for n in out["notes"]) and not any(s["field"] == "week" for s in out["suggestions"])
    out = rs.suggest(_weeks(), ROUTINE, [], [{"ip": "10.42.0.22", "label": "anna_laptop"}], today=TODAY)
    assert any("no phone" in n for n in out["notes"])


def test_away_periods_incomplete_days_and_too_few_nights_are_left_out():
    days = _weeks()
    days[-1]["complete"] = False
    away = [{"from": (TODAY - timedelta(days=28)).isoformat(), "to": (TODAY - timedelta(days=4)).isoformat()}]
    out = rs.suggest(days, ROUTINE, away, PHONE, today=TODAY)
    assert out["window"]["days"] == 2 and out["suggestions"] == []
    assert rs.suggest([], ROUTINE, [], PHONE, today=TODAY)["notes"]


def test_no_plan_yet_proposes_from_the_weekdays():
    out = by_id(rs.suggest(_weeks(), None, [], PHONE, today=TODAY))
    assert out["bedtime"]["current"] is None and out["bedtime"]["proposed"] == "00:45"
    assert out["week.mon.am"]["proposed"] == "away" and out["week.wed.am"]["proposed"] == "home"
    assert out["week.sun.pm"]["proposed"] == "free"


def test_phone_names_from_labels_or_linked_routine_devices():
    devices = [{"ip": "10.0.0.2", "label": "Anna iPhone"}, {"ip": "10.0.0.3", "label": "dev3"}, {"ip": "10.0.0.4", "label": "laptop"}]
    routine = {"devices": [{"name": "my mobile", "kind": "phone", "ip": "10.0.0.3"}]}
    assert rs.phone_names(devices, routine) == ["Anna iPhone", "dev3"]
    assert rs.plan_minutes("22:30", evening=True) == -90 and rs.plan_minutes("00:45", evening=True) == 45
    assert rs.clock(-90) == "22:30" and rs.clock(52) == "00:45"
