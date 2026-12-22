"""Where the typical range comes from, per person (api.typical_reference): the scripted personas are compared with each
other, a real person with published norms until enough other real people are in the reference group."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from cmn_frontend import api, assistant, auth, fasl, notify, observed as ob, orgs
from cmn_frontend.api import create_app
from cmn_frontend.profiles import Device, Profile, ProfileStore
from cmn_frontend.store import DayStore
from fixtures import make_run

FIRST = date(2026, 11, 2)
NORM_TRACKS = {"quiet_hours", "online_hours"}          # what the norms have a range for at 15-18
ENOUGH, DAYS = ob.MIN_REFERENCE_PEOPLE, ob.MIN_REFERENCE_PERSON_DAYS


def write_days(settings, source: str, n: int = 14, short_nights: int = 0, shift: int = 0) -> None:
    """`n` days in use from 08:00 to 22:00 every other slot (7 h), quiet from about 22:00 (`shift` slots later) to 08:00;
    on the last `short_nights` days the evening goes on until 02:30 and the morning starts at 06:00. With counts for
    the packet and the organisation rule."""
    store = DayStore(settings.cache_dir)
    for i in range(n):
        on = [96 <= b < 264 + shift and b % 2 == 0 for b in range(288)]
        if i >= n - short_nights:
            on = [b < 30 or b >= 72 for b in range(288)]
        day = FIRST + timedelta(days=i)
        store.save(source, day, {
            "metrics": {"C2_F3_ChatSessionCount": 10 + i % 3, "C2_F1_UniqueSLD": 40 + i % 5},
            "packets_kept": 1000, "n_partitions": 288, "last_partition_start": f"{day}T23:55:00",
            "activity": {"bin_minutes": 5, "total": [200 if x else 0 for x in on], "orgs": [9 if x else 1 for x in on],
                         "orgs_version": orgs.signature()}})


ORGS = {"rule": "orgs", "cutoff": 5}


def save(settings, *people: Profile) -> None:
    """Straight into profiles.json: the synthetic people have day records, but no partitions (ProfileStore.upsert
    asks for a known source)."""
    store = ProfileStore(settings)
    store._save([*store.all(), *people])


def person(pid: str, **kw) -> Profile:
    return Profile(pid, pid.title(), f"gw_{pid}_a", **{"in_use": dict(ORGS), **kw})


@pytest.fixture
def portal(tmp_path, monkeypatch):
    """Two personas, and Lea: a real person counted with the organisation rule, with five short nights at the end."""
    for name in ("CMN_REFERENCE_SOURCE", "CMN_NORM_AGE_BAND", "CMN_ACTIVE_ORGS", "CMN_ACTIVE_PACKETS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(api, "_ATTENTION_CACHE", {})
    s = make_run(tmp_path)
    for pid in ("ben", "maria"):
        save(s, Profile(pid, pid.title(), f"gw_{pid}_a", persona=f"gw_{pid}_a"))
        write_days(s, f"gw_{pid}_a")
    save(s, person("lea"))
    write_days(s, "gw_lea_a", n=21, short_nights=5)
    users = auth.UserStore(s.home_dir)
    users.add("doc", "pw-doc", "multi", ["*"], professional=True)
    users.add("parent", "pw-parent", "multi", ["lea"])
    users.add("lea", "pw-lea", "single", ["lea"])
    return s


def add_people(s, n: int, start: int = 0, days: int = 14, **kw) -> None:
    """`n` real people whose days count as typical."""
    for i in range(start, start + n):
        save(s, person(f"vol{i}", **{"reference": "all", **kw}))
        write_days(s, f"gw_vol{i}_a", n=days, shift=i % 5)


def timeline(s, pid: str, *source):
    return api.build_timeline(ProfileStore(s).get(pid), s, fasl.load_config(s.fasl_config), *source)


def reference(s, pid: str, *source):
    return timeline(s, pid, *source)["observed"]["reference"]


def login(s, user: str) -> TestClient:
    c = TestClient(create_app(s))
    assert c.post("/api/login", json={"username": user, "password": f"pw-{user}"}).status_code == 200
    return c


# ---- the four cases ----

def test_a_persona_is_compared_with_the_other_personas_only(portal):
    before = timeline(portal, "ben")["observed"]
    ref = before["reference"]
    assert ref["source"] == "pooled" and ref["n_people"] == 1 and ref["n_days"] == 14
    assert "group" not in ref                                  # nothing new for the personas
    add_people(portal, ENOUGH + 1, in_use={"rule": "packets"})     # even with the personas' own rule
    assert timeline(portal, "ben")["observed"] == before


def test_a_real_person_gets_the_norms_at_the_start(portal):
    ref = reference(portal, "lea")
    assert ref["source"] == "external" and ref["age_band"] == "15-18" and set(ref["tracks"]) == NORM_TRACKS
    assert ref["group"] == {"people": 0, "needed": ENOUGH, "days": DAYS}     # the personas don't count
    flags = {f["id"]: f for f in timeline(portal, "lea")["observed"]["flags"] if f["basis"] == "reference"}
    # the norms have no range for clock times, use at night, chats or sites: no such flag can come from them
    assert {f["track"] for f in flags.values()} <= NORM_TRACKS and flags["ref_shorter_quiet"]["count"] == 5
    assert "published norms" in flags["ref_shorter_quiet"]["phrase"]
    assert "reference group" not in json.dumps(list(flags.values()))


def test_a_real_person_gets_the_other_real_people_once_there_are_enough(portal):
    add_people(portal, ENOUGH - 1)
    ref = reference(portal, "lea")
    assert ref["source"] == "external" and ref["group"]["people"] == ENOUGH - 1
    add_people(portal, 1, start=ENOUGH - 1)
    ref = reference(portal, "lea")
    assert ref["source"] == "pooled" and ref["group"]["people"] == ENOUGH == ref["n_people"]
    assert ref["n_days"] == ENOUGH * DAYS                        # the last 7 of 14 days each, no persona's days
    assert {"quiet_start", "chat_sessions", "sites", "night_minutes"} | NORM_TRACKS <= set(ref["tracks"])
    flags = [f for f in timeline(portal, "lea")["observed"]["flags"] if f["basis"] == "reference"]
    assert {"ref_shorter_quiet", "ref_later_nights"} <= {f["id"] for f in flags}
    assert all("reference group" in f["phrase"] for f in flags)


@pytest.mark.parametrize("last", [
    {"in_use": {"rule": "packets"}},            # another "in use" rule: not comparable
    {"days": DAYS - 1},                         # too few days
    {"reference": "none"}, {"reference": None}, # not in the group (the default for a real person)
])
def test_who_does_not_count_as_another_person(portal, last):
    add_people(portal, ENOUGH - 1)
    add_people(portal, 1, start=ENOUGH - 1, **last)
    ref = reference(portal, "lea")
    assert ref["source"] == "external" and ref["group"]["people"] == ENOUGH - 1


def test_an_explicit_choice_wins(portal, monkeypatch):
    # per request
    assert reference(portal, "ben", "external")["source"] == "external"
    adult = reference(portal, "lea", "external", "19-24")
    assert adult["age_band"] == "19-24" and "group" not in adult
    assert reference(portal, "lea", "pooled") is None            # nobody else yet, and never the personas
    add_people(portal, 1)
    one = reference(portal, "lea", "pooled")
    assert one["source"] == "pooled" and one["n_people"] == 1 and "group" not in one
    # for the whole portal; the request still wins over it
    monkeypatch.setenv("CMN_REFERENCE_SOURCE", "external")
    assert reference(portal, "ben")["source"] == "external"
    assert reference(portal, "ben", "pooled")["source"] == "pooled"
    monkeypatch.setenv("CMN_REFERENCE_SOURCE", "pooled")
    assert reference(portal, "lea")["n_people"] == 1
    monkeypatch.setenv("CMN_REFERENCE_SOURCE", "nonsense")       # as if it were not set
    assert (reference(portal, "ben")["source"], reference(portal, "lea")["source"]) == ("pooled", "external")


# ---- details of the change to other people ----

def test_a_track_of_too_few_people_gets_no_range(portal, monkeypatch):
    add_people(portal, ENOUGH)
    real = api._reference_values

    def few_chats(p, settings):
        vals, rule = real(p, settings)
        return ({k: v for k, v in vals.items() if k != "chat_sessions" or p.id == "vol0"}, rule)
    monkeypatch.setattr(api, "_reference_values", few_chats)
    ref = reference(portal, "lea")
    assert ref["source"] == "pooled" and "chat_sessions" not in ref["tracks"] and "sites" in ref["tracks"]


def test_the_change_to_other_people_never_takes_a_range_away(portal, monkeypatch):
    """Enough people for the time in use, not for the quiet window: the norms stay, they have a range for both."""
    add_people(portal, ENOUGH)
    real = api._reference_values

    def no_nights(p, settings):
        vals, rule = real(p, settings)
        return ({k: v for k, v in vals.items() if k != "quiet_hours" or p.id != "vol0"}, rule)
    monkeypatch.setattr(api, "_reference_values", no_nights)
    ref = reference(portal, "lea")
    assert ref["source"] == "external" and ref["group"]["people"] == ENOUGH - 1


def test_one_person_with_many_days_does_not_set_the_range(portal):
    """Everybody adds the same number of days, however long they have been recorded (review of PR 106)."""
    add_people(portal, ENOUGH, days=DAYS + 1)
    before = reference(portal, "lea")
    write_days(portal, "gw_vol0_a", n=120, short_nights=120)     # one of them: four months of short nights
    after = reference(portal, "lea")
    assert after["source"] == "pooled" and after["n_days"] == before["n_days"] == ENOUGH * DAYS
    for ref in (before, after):
        assert ref["tracks"]["quiet_hours"]["n"] == ENOUGH * DAYS
        assert ref["tracks"]["quiet_hours"]["p16"] > 9           # the short nights are 3.5 h
    assert after["tracks"]["quiet_hours"]["p50"] == pytest.approx(before["tracks"]["quiet_hours"]["p50"], abs=0.2)


PHONE, LAPTOP = Device("10.42.1.21", "phone"), Device("10.42.1.22", "laptop")


@pytest.mark.parametrize("first, second, people", [
    ({}, {}, 1),                                                                            # all devices, twice
    ({}, {"all_devices": False, "devices": [PHONE]}, 1),                                    # all, and one of them
    ({"all_devices": False, "devices": [PHONE, LAPTOP]}, {"all_devices": False, "devices": [PHONE]}, 1),
    ({"all_devices": False, "devices": [LAPTOP]}, {"all_devices": False, "devices": [PHONE]}, 2),   # two people
])
def test_profiles_that_share_devices_count_as_one_person(portal, first, second, people):
    """Two profiles on the same traffic are one person, two people behind one gateway stay two (review of PR 106)."""
    add_people(portal, ENOUGH - people)
    for pid, kw in (("home1", first), ("home2", second)):
        p = person(pid, reference="all", **kw)
        p.source = "gw_home_a"
        save(portal, p)
        write_days(portal, p.cache_name)
    ref = reference(portal, "lea")
    assert ref["source"] == "pooled" and ref["group"]["people"] == ref["n_people"] == ENOUGH
    assert ref["n_days"] == ENOUGH * DAYS


def test_two_profiles_each_do_not_make_enough_people(portal):
    add_people(portal, ENOUGH // 2)
    for i in range(ENOUGH // 2):
        p = person(f"copy{i}", reference="all")
        p.source = f"gw_vol{i}_a"
        save(portal, p)
    ref = reference(portal, "lea")
    assert ref["source"] == "external" and ref["group"]["people"] == ENOUGH // 2


def test_the_norms_follow_the_portals_age_band(portal, monkeypatch):
    monkeypatch.setenv("CMN_NORM_AGE_BAND", "19-24")
    ref = reference(portal, "lea")
    assert ref["age_band"] == "19-24" and set(ref["tracks"]) == {"quiet_hours"}


# ---- person list, flags, emails, timeline and assistant agree ----

@pytest.mark.parametrize("others", [0, ENOUGH])
def test_every_place_uses_the_same_source(portal, others):
    c = login(portal, "doc")
    c.get("/api/profiles")                                       # a filled cache must not keep the old source
    add_people(portal, others)
    want = "pooled" if others else "external"
    tl = c.get("/api/profiles/lea").json()
    assert tl["observed"]["reference"]["source"] == want
    risks = {f["id"] for f in tl["observed"]["flags"] if f["kind"] == "risk"}
    assert "ref_shorter_quiet" in risks and ("ref_later_nights" in risks) == bool(others)
    # the person list
    row = next(p for p in c.get("/api/profiles").json() if p["id"] == "lea")
    assert row["attention"]["flags"] == len(risks)
    # the emails
    items = notify.Notifier(portal, sender=object()).items_for(auth.UserStore(portal.home_dir).get("doc"), {})
    assert {i.flag_id for i in items if i.profile_id == "lea"} == risks
    # the assistant
    doc = assistant.build_context(tl, fasl.load_config(portal.fasl_config), False, {})["observed_behaviour"]
    assert doc["typical_reference"]["source"] == want
    compared = {f["compared_with"] for f in doc["flags"] if f["id"].startswith("ref_")}
    assert compared == {"typical range (other people's usual weeks)" if others
                        else "typical range (published norms for an age group)"}


def test_parents_see_the_norms_and_no_names_of_others(portal):
    c = login(portal, "parent")
    assert c.get("/api/profiles/lea").json()["observed"]["reference"]["source"] == "external"
    add_people(portal, ENOUGH)
    ref = c.get("/api/profiles/lea").json()["observed"]["reference"]
    assert ref["source"] == "pooled" and ref["people"] == [] and ref["n_people"] == ENOUGH


@pytest.mark.parametrize("others", [0, ENOUGH])
def test_the_person_never_sees_the_comparison(portal, others):
    add_people(portal, others)
    c = login(portal, "lea")
    for query in ("", "?reference=external", "?reference=pooled"):
        tl = c.get(f"/api/profiles/lea{query}").json()
        assert tl["observed"]["reference"] is None
        assert all(f["basis"] != "reference" for f in tl["observed"]["flags"])
        assert not any({"deviation_ref", "percentile_ref"} & set(d["observed"]) for d in tl["days"])
        tl["observed"]["params"].pop("typical_range")            # P16 and P84, the same for everybody: no value
        text = json.dumps(tl).lower()
        assert "published norm" not in text and "typical" not in text
    assert c.get("/api/norms").status_code == 403


# ---- the assistant's instructions ----

def test_the_assistant_is_told_when_typical_means_norms():
    norm = assistant.system_blocks({"observed_behaviour": {"typical_reference": {"source": "external"}}}, False)
    pooled = assistant.system_blocks({"observed_behaviour": {"typical_reference": {"source": "pooled"}}}, False)
    plain = assistant.system_blocks({}, False)
    assert assistant.SYSTEM_NORMS in norm[0]["text"]
    assert pooled[0]["text"] == plain[0]["text"] and assistant.SYSTEM_NORMS not in plain[0]["text"]  # personas: as before
    person_view = assistant.system_blocks({"observed_behaviour": {"typical_reference": {"source": "external"}}}, True)
    assert assistant.SYSTEM_NORMS not in person_view[0]["text"]
