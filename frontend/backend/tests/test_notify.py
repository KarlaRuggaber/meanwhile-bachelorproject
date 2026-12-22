"""Email notifications for clinicians (notify.py, process/Notifications.md)."""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cmn_frontend import auth, notify
from cmn_frontend.api import create_app
from cmn_frontend.groundtruth import LOCAL_TZ
from cmn_frontend.notes import NoteStore
from cmn_frontend.profiles import Profile, ProfileStore

from fixtures import make_run

TODAY = "2026-12-03"


def at(hour: int, minute: int = 25, day: str = TODAY) -> datetime:
    return datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}").replace(tzinfo=LOCAL_TZ)


def flag(fid: str, days: list[str], kind: str = "risk", **kw):
    return {"id": fid, "kind": kind, "days": days, "title": f"Title {fid}", "text": "4.2 h at 03:10 on nzz.ch", **kw}


def day(date: str, complete: bool = True, sensitive: bool = False, phase: str = "current", **obs):
    return {"date": date, "complete": complete, "phase": phase,
            "observed": {"has_data": True, "day_type": "workday", "sensitive": [{"label": "x"}] if sensitive else [],
                         **obs}}


def timeline(flags=(), days=None, sensitive_on: bool = True):
    return {"days": days or [day("2026-12-02"), day(TODAY, complete=False)],
            "observed": {"flags": list(flags), "focus": {"sensitive_sites": {"enabled": sensitive_on}}}}


class Outbox:
    configured = True

    def __init__(self, fail: bool = False):
        self.sent: list[tuple[str, str, str]] = []
        self.fail = fail

    def send(self, to, subject, text):
        if self.fail:
            raise OSError("connection refused")
        self.sent.append((to, subject, text))


@pytest.fixture
def home(tmp_path):
    s = SimpleNamespace(home_dir=tmp_path)
    ProfileStore(s)._save([Profile("maria", "Maria", "gw_real_a"), Profile("tom", "Tom", "gw_real_b"),
                           Profile("ben", "Ben", "gw_insomnia_a", persona="gw_insomnia_a")])
    users = auth.UserStore(tmp_path)
    users.add("doc", "pw", "multi", ["*"], professional=True)
    users.add("dr-one", "pw", "multi", ["tom"], professional=True)
    users.add("mum", "pw", "multi", ["maria"])                    # a parent: never notified
    prefs = notify.PrefStore(tmp_path)
    prefs.save("doc", notify.Prefs(email="doc@example.org"))
    prefs.save("dr-one", notify.Prefs(email="one@example.org"))
    prefs.save("mum", notify.Prefs(email="mum@example.org"))
    return s


def run(s, tls, now, outbox=None, **kw):
    outbox = outbox if outbox is not None else Outbox()
    n = notify.Notifier(s, sender=outbox, now=now, timeline=lambda p: tls[p.id], log=lambda _: None)
    return n, n.run(**kw), outbox


def seeded(s, tls, now=at(6)):
    """The first run records what is open and sends nothing."""
    _, done, box = run(s, tls, now)
    assert done == [] and box.sent == []


def test_first_run_records_and_sends_nothing_then_new_days_are_sent(home):
    tls = {"maria": timeline([flag("night_use", ["2026-12-01"])]), "tom": timeline(), "ben": timeline([flag("x", ["2026-12-01"])])}
    seeded(home, tls)
    _, done, box = run(home, tls, at(7))
    assert box.sent == []                                         # the flag that was open at the start is not new
    tls["maria"] = timeline([flag("night_use", ["2026-12-01", "2026-12-02"])])
    _, done, box = run(home, tls, at(7, day="2026-12-04"))
    assert [(to, subject) for to, subject, _ in box.sent] == [("doc@example.org", "Meanwhile: 1 person has new observations")]
    _, done, box = run(home, tls, at(8, day="2026-12-04"))
    assert box.sent == []                                         # the same newest day: never twice


def test_seed_command_records_without_sending(home):
    tls = {"maria": timeline([flag("night_use", ["2026-12-01"])]), "tom": timeline(), "ben": timeline()}
    n = notify.Notifier(home, sender=Outbox(), now=at(7), timeline=lambda p: tls[p.id], log=lambda _: None)
    assert n.seed() == {"doc": 1, "dr-one": 0}
    _, done, box = run(home, tls, at(8))
    assert box.sent == []


def test_only_professionals_with_an_address_and_only_people_they_see(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    notify.PrefStore(home.home_dir).save("dr-one", notify.Prefs(email=""))
    seeded(home, tls)
    tls["maria"] = timeline([flag("night_use", [TODAY])])
    tls["tom"] = timeline([flag("quiet", [TODAY])])
    _, done, box = run(home, tls, at(8))
    assert [to for to, _, _ in box.sent] == ["doc@example.org"]  # no parent, no clinician without an address
    notify.PrefStore(home.home_dir).save("dr-one", notify.Prefs(email="one@example.org"))
    seeded(home, tls, at(9))                                      # first run for dr-one: recorded, nothing sent
    tls["tom"] = timeline([flag("quiet", [TODAY, "2026-12-04"])])
    tls["maria"] = timeline([flag("night_use", [TODAY, "2026-12-04"])])
    _, done, box = run(home, tls, at(7, day="2026-12-04"))
    texts = {to: subject for to, subject, _ in box.sent}
    assert texts == {"doc@example.org": "Meanwhile: 2 people have new observations",
                     "one@example.org": "Meanwhile: 1 person has new observations"}   # dr-one sees Tom only


def test_personas_only_in_the_demo(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls)
    tls["ben"] = timeline([flag("night_use", [TODAY]), flag("sensitive_sites", [TODAY], sensitive=True)])
    _, done, box = run(home, tls, at(8))
    assert box.sent == []
    n = notify.Notifier(home, sender=Outbox(), now=at(8), timeline=lambda p: tls[p.id], log=lambda _: None)
    out = n.demo("doc")
    assert out["subject"] == "Meanwhile: 1 person has new observations (1 needs a look)"
    assert n.sender.sent[0][0] == "doc@example.org"
    _, done, box = run(home, tls, at(9))
    assert box.sent == []                                         # the demo changed no state


def test_seen_marks_count_only_when_the_clinician_set_them(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls)
    tls["maria"] = timeline([flag("night_use", [TODAY])])
    notes = NoteStore(home.home_dir)
    notes.mark_seen("maria", "night_use", TODAY, "mum")           # a parent's mark does not stop the clinician's email
    _, done, box = run(home, tls, at(8))
    assert len(box.sent) == 1
    tls["maria"] = timeline([flag("night_use", [TODAY, "2026-12-04"])])
    notes.mark_seen("maria", "night_use", "2026-12-04", "doc")    # the clinician's own mark does
    _, done, box = run(home, tls, at(8, day="2026-12-04"))
    assert box.sent == []


def test_change_flags_are_never_notified(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls)
    tls["maria"] = timeline([flag("change_night_use", [TODAY], kind="change")])
    _, done, box = run(home, tls, at(8))
    assert box.sent == []


def test_crisis_sites_on_the_running_day_right_away_and_never_again(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls)
    notify.PrefStore(home.home_dir).save("doc", notify.Prefs(email="doc@example.org", digest_hour=8))
    run(home, tls, at(8))                                         # today's digest hour passes with nothing new
    # a visit at 13:50 today, the day still incomplete: no portal flag yet, a message at 14:25
    tls["maria"] = timeline(days=[day("2026-12-02"), day(TODAY, complete=False, sensitive=True)])
    _, done, box = run(home, tls, at(14))
    assert [e["kind"] for e in done] == ["immediate"]
    assert box.sent[0][1] == "Meanwhile: 1 person needs a look"
    _, done, box = run(home, tls, at(15))
    assert box.sent == []
    # the next morning the day is complete and the portal's flag has the same newest day: nothing again
    tls["maria"] = timeline([flag("sensitive_sites", [TODAY], sensitive=True)],
                            days=[day(TODAY, sensitive=True), day("2026-12-04", complete=False)])
    _, done, box = run(home, tls, at(8, day="2026-12-04"))
    assert box.sent == []                                         # nor in the digest


def test_crisis_sites_follow_the_portal_rules(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls)
    for days, on in (([day(TODAY, complete=False, sensitive=True, phase="baseline")], True),
                     ([day(TODAY, complete=False, sensitive=True, day_type="away_period")], True),
                     ([day(TODAY, complete=False, sensitive=True, has_data=False)], True),
                     ([day(TODAY, complete=False, sensitive=True)], False)):
        tls["maria"] = timeline(days=days, sensitive_on=on)
        _, done, box = run(home, tls, at(14))
        assert box.sent == [], days


def test_quiet_hours_and_the_digest_once_a_day(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls, at(5))
    notify.PrefStore(home.home_dir).save("doc", notify.Prefs(email="doc@example.org", digest_hour=9))
    tls["maria"] = timeline(days=[day("2026-12-02"), day(TODAY, complete=False, sensitive=True)])
    _, done, box = run(home, tls, at(6))                          # a crisis visit at night: not before 07:00
    assert box.sent == []
    _, done, box = run(home, tls, at(7))
    assert [e["kind"] for e in done] == ["immediate"]
    tls["tom"] = timeline([flag("quiet", [TODAY])])
    _, done, box = run(home, tls, at(8))                          # not a crisis: waits for the digest
    assert box.sent == []
    _, done, box = run(home, tls, at(10))                         # 09:25 was missed: the digest goes out at 10:25
    assert [e["kind"] for e in done] == ["digest"] and box.sent[0][1] == "Meanwhile: 1 person has new observations"
    tls["tom"] = timeline([flag("quiet", [TODAY]), flag("night_use", [TODAY])])
    _, done, box = run(home, tls, at(11))                         # one digest a day: the next waits for tomorrow
    assert box.sent == []
    _, done, box = run(home, tls, at(9, day="2026-12-04"))
    assert [(e["user"], e["kind"]) for e in done] == [("doc", "digest"), ("dr-one", "digest")]   # dr-one sees Tom too


def test_an_empty_digest_hour_counts_as_done(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls, at(5))
    _, done, box = run(home, tls, at(7))                          # nothing new at the digest hour
    tls["tom"] = timeline([flag("quiet", [TODAY])])
    _, done, box = run(home, tls, at(15))
    assert box.sent == []                                         # no afternoon digest; tomorrow's has it


def test_a_failed_send_is_tried_again(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls)
    tls["maria"] = timeline([flag("night_use", [TODAY])])
    _, done, box = run(home, tls, at(7), Outbox(fail=True))
    assert done == []
    _, done, box = run(home, tls, at(8))
    assert [e["kind"] for e in done] == ["digest"]


def test_the_message_names_nobody_by_default_and_never_holds_values_or_sites(home, monkeypatch):
    monkeypatch.setenv("CMN_PORTAL_URL", "https://portal.example/")
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls)
    tls["maria"] = timeline([flag("night_use", [TODAY]), flag("sensitive_sites", [TODAY], sensitive=True,
                                                               names=["Crisis line"], text="147.ch at 02:10")])
    tls["tom"] = timeline([flag("quiet", [TODAY])])
    _, done, box = run(home, tls, at(7))
    to, subject, text = box.sent[0]
    assert subject == "Meanwhile: 2 people have new observations (1 needs a look)"
    for secret in ("Maria", "Tom", "147", "02:10", "nzz", "4.2", "Crisis line", "Title"):
        assert secret not in subject + text
    assert "https://portal.example/" in text and "not an emergency service" in text


def test_names_when_switched_on(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls)
    notify.PrefStore(home.home_dir).save("doc", notify.Prefs(email="doc@example.org", names=True))
    tls["maria"] = timeline([flag("night_use", [TODAY]), flag("sensitive_sites", [TODAY], sensitive=True)])
    tls["tom"] = timeline([flag("quiet", [TODAY]), flag("night_use", [TODAY])])
    _, done, box = run(home, tls, at(7))
    _, subject, text = box.sent[0]
    assert subject == "Meanwhile: new observations for Maria, Tom"
    assert "Maria: crisis or self-harm sites, 1 more new\nTom: 2 new\n" in text
    for secret in ("147", "nzz", "4.2", "Title"):
        assert secret not in subject + text


def test_dry_run_sends_and_records_nothing(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls)
    tls["maria"] = timeline([flag("night_use", [TODAY])])
    _, done, box = run(home, tls, at(7), dry_run=True)
    assert box.sent == [] and done[0]["subject"] == "Meanwhile: 1 person has new observations"
    _, done, box = run(home, tls, at(8))
    assert len(box.sent) == 1


def test_the_log_keeps_30_days(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls)
    tls["maria"] = timeline([flag("night_use", ["2026-11-01"])])
    run(home, tls, at(7, day="2026-11-01"))
    tls["maria"] = timeline([flag("night_use", ["2026-11-01", TODAY])])
    run(home, tls, at(7))
    sent = json.loads((home.home_dir / notify.STATE_FILE).read_text())["sent"]
    assert [e["at"][:10] for e in sent] == [TODAY]


def test_prefs_validate_and_default_on(tmp_path):
    prefs = notify.PrefStore(tmp_path)
    p = prefs.get("new")
    assert p.enabled and not p.names and p.immediate and p.digest_hour == 7 and not p.active   # on, but no address
    with pytest.raises(ValueError):
        prefs.save("new", notify.Prefs(email="not an address"))
    with pytest.raises(ValueError):
        prefs.save("new", notify.Prefs(email="a@b.ch", digest_hour=24))
    assert prefs.save("new", notify.Prefs(email=" a@b.ch ")).email == "a@b.ch"
    assert oct((tmp_path / notify.SETTINGS_FILE).stat().st_mode)[-3:] == "600"


def test_smtp_sender_needs_its_settings(monkeypatch):
    for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    s = notify.SmtpSender()
    assert not s.configured
    with pytest.raises(notify.NotConfigured):
        s.send("a@b.ch", "x", "y")
    monkeypatch.setenv("SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("SMTP_USER", "meanwhile@example.org")
    monkeypatch.setenv("SMTP_PASSWORD", "app-password")
    s = notify.SmtpSender()
    assert s.configured and "app-password" not in repr(s)


def test_api_for_professionals_only(tmp_path):
    s = make_run(tmp_path)
    users = auth.UserStore(s.home_dir)
    users.add("doc", "pw-doc", "multi", ["*"], professional=True)
    users.add("mum", "pw-mum", "multi", ["*"])
    box = Outbox()
    app = create_app(s, mail_sender=box)

    def client(name, pw):
        c = TestClient(app)
        assert c.post("/api/login", json={"username": name, "password": pw}).status_code == 200
        return c

    assert client("mum", "pw-mum").get("/api/notify").status_code == 403
    doc = client("doc", "pw-doc")
    st = doc.get("/api/notify").json()
    assert st["enabled"] and st["email"] == "" and st["configured"] and st["day_hours"] == [7, 21]
    assert doc.post("/api/notify/test").status_code == 409                       # no address yet
    assert doc.put("/api/notify", json={"enabled": True, "email": "nope"}).status_code == 422
    st = doc.put("/api/notify", json={"enabled": True, "email": "doc@example.org", "digest_hour": 8,
                                      "immediate": False, "names": True}).json()
    assert (st["email"], st["digest_hour"], st["immediate"], st["names"]) == ("doc@example.org", 8, False, True)
    r = doc.post("/api/notify/test")
    assert r.status_code == 200 and box.sent[0][0] == "doc@example.org" and "test message" in box.sent[0][1]
    assert doc.post("/api/notify/test").status_code == 429                       # one a minute


def test_api_says_when_sending_is_not_set_up(tmp_path, monkeypatch):
    for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    s = make_run(tmp_path)
    auth.UserStore(s.home_dir).add("doc", "pw-doc", "multi", ["*"], professional=True)
    c = TestClient(create_app(s))
    assert c.post("/api/login", json={"username": "doc", "password": "pw-doc"}).status_code == 200
    assert c.get("/api/notify").json()["configured"] is False
    c.put("/api/notify", json={"enabled": True, "email": "doc@example.org"})
    r = c.post("/api/notify/test")
    assert r.status_code == 503 and "not set up" in r.json()["detail"]


def test_smtp_uses_implicit_tls_on_465_and_sets_reply_to(monkeypatch):
    sent = {}

    class FakeSSL:
        def __init__(self, host, port, timeout=None, context=None):
            sent["where"] = (host, port)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, user, password):
            sent["login"] = user

        def send_message(self, msg):
            sent["msg"] = msg

    monkeypatch.setattr(notify.smtplib, "SMTP_SSL", FakeSSL)
    monkeypatch.setattr(notify.smtplib, "SMTP", lambda *a, **k: pytest.fail("port 465 must not use STARTTLS"))
    s = notify.SmtpSender(host="smtp.resend.com", port=465, user="resend", password="key",
                          sender="Meanwhile <meanwhile@notify.example.org>", reply_to="team@example.org")
    s.send("doc@example.org", "Subject", "Text")
    assert sent["where"] == ("smtp.resend.com", 465) and sent["login"] == "resend"
    assert sent["msg"]["From"] == "Meanwhile <meanwhile@notify.example.org>" and sent["msg"]["Reply-To"] == "team@example.org"
    assert sent["msg"]["Date"] and sent["msg"]["Message-ID"].endswith("@notify.example.org>")   # spam filters want both
    s.reply_to = ""
    s.send("doc@example.org", "Subject", "Text")
    assert sent["msg"]["Reply-To"] is None


def test_one_broken_person_does_not_stop_the_others(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls)
    tls["tom"] = timeline([flag("quiet", [TODAY])])
    logs = []

    def tl(p):
        if p.id == "maria":
            raise ValueError("broken day record")
        return tls[p.id]

    n = notify.Notifier(home, sender=Outbox(), now=at(7), timeline=tl, log=logs.append)
    done = n.run()
    assert [(e["user"], e["items"]) for e in done] == [("doc", 1), ("dr-one", 1)]   # Tom still reaches both
    assert logs == ["person maria: no timeline (ValueError); skipped this run"]       # once per run, no data
    state = json.loads((home.home_dir / notify.STATE_FILE).read_text())
    assert state["users"]["doc"]["notified"]["tom"] == {"quiet": TODAY} and state["users"]["doc"]["last_digest"] == TODAY


def test_immediate_names_say_new_not_today(home):
    tls = {"maria": timeline(), "tom": timeline(), "ben": timeline()}
    seeded(home, tls)
    notify.PrefStore(home.home_dir).save("doc", notify.Prefs(email="doc@example.org", names=True, digest_hour=5))
    run(home, tls, at(5))                                         # the digest hour passes with nothing new
    # the newest day is yesterday's (today has no data yet): a visit at 23:00 goes out in the morning as "new"
    tls["maria"] = timeline(days=[day("2026-12-01"), day("2026-12-02", complete=False, sensitive=True)])
    _, done, box = run(home, tls, at(7))
    _, subject, text = box.sent[0]
    assert subject == "Meanwhile: Maria needs a look"
    assert text.startswith("Maria needs a look: new visits to crisis or self-harm sites.\n")
    assert "today" not in subject + text


def test_the_body_says_what_is_new_not_only_the_subject():
    I = notify.Item
    items = [I("ben", "Ben", "a", TODAY, False), I("maria", "Maria", "sensitive_sites", TODAY, True),
             I("maria", "Maria", "b", TODAY, False)]
    subject, text = notify.compose(items, names=False)
    assert subject == "Meanwhile: 2 people have new observations (1 needs a look)"
    assert text.startswith("2 people have new observations since the last email.\n1 of them needs a look.\n")
    subject, text = notify.compose(items[1:2], names=False)
    assert text.startswith("1 person has new observations since the last email.\nThis person needs a look.\n")
    subject, text = notify.compose(items[1:2], names=False, kind="immediate")
    assert text.startswith("1 person needs a look: new visits to crisis or self-harm sites.\n\n"
                           "This email comes right away (07:00–21:00)")
    subject, text = notify.compose(items, names=True)
    assert text.startswith("New observations since the last email:\n\nBen: 1 new\nMaria: crisis or self-harm sites, 1 more new\n")
    for _, t in (notify.compose(items, False), notify.compose(items, True), notify.compose(items[1:2], False, "immediate")):
        assert "\n-- \nMeanwhile is not watched around the clock" in t     # the footer as a signature
