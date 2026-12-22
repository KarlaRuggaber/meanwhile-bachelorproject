"""Registration, PR 3 (process/Registration.md 3.3 to 3.5, 3.7, 3.9 and section 7): invite and reset links, consent with
the under-18 entry, the log, the assigned clinicians and the command line.

The two new stores (invites.json, consent.json) are also in test_unreadable_files.py and test_locked_saves.py.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from cmn_frontend import api as api_mod, auth, invites as invites_mod, notify, ratelimit
from cmn_frontend.api import create_app
from cmn_frontend.assistant import AssistantConfig
from cmn_frontend.audit import COMMAND_LINE, AuditLog
from cmn_frontend.consent import CONSENT_VERSION, ConsentStore
from cmn_frontend.invites import INVITE_DAYS, InviteStore
from cmn_frontend.profiles import Device, Profile, ProfileStore

from fixtures import DS, make_run
from test_registration_ids import BACKEND, cli_env

PORTAL_URL = "https://cmn-gateway.example.ts.net/"
PASSWORD = "a long password"
PHONE_A, PHONE_B = "10.42.2.21", "10.42.2.22"


@pytest.fixture
def portal(tmp_path, monkeypatch):
    monkeypatch.setenv("CMN_PORTAL_URL", PORTAL_URL)
    s = replace(make_run(tmp_path), devices_real=tmp_path / "devices.real.csv")
    ProfileStore(s).upsert(Profile("tester", "Tester", DS))
    users = auth.UserStore(s.home_dir)
    users.add("doc", "pw-doc", "multi", ["*"], professional=True)
    users.add("doc2", "pw-doc2", "multi", ["*"], professional=True)
    users.add("mum", "pw-mum", "multi", [])            # a parent, no person yet
    return s


def login(s, user, pw, **kw):
    c = TestClient(create_app(s, **kw))
    r = c.post("/api/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return c


def anonymous(s, **kw):
    return TestClient(create_app(s, **kw))


def add_person(c, name="Lea M.", **extra) -> str:
    r = c.post("/api/profiles", json={"name": name, **extra})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def make_invite(c, pid, kind="patient", **extra) -> tuple[dict, str]:
    """(the answer, the token)"""
    r = c.post(f"/api/profiles/{pid}/invites", json={"kind": kind, **extra})
    assert r.status_code == 200, r.text
    out = r.json()
    return out, out["link"].split("#invite=", 1)[1]


def accept(c, token, username=None, password=PASSWORD, consent=True, version=CONSENT_VERSION, headers=None):
    body = {"token": token, "password": password, "consent": consent, "consent_version": version}
    if username is not None:
        body["username"] = username
    return c.post("/api/invite/accept", json=body, headers=headers or {})


def events(s, name=None):
    return [e for e in AuditLog(s.home_dir).entries() if name is None or e["event"] == name]


def home_text(s) -> str:
    """Every file the portal wrote in its home, as text."""
    return "".join(p.read_text(encoding="utf-8", errors="replace") for p in sorted(s.home_dir.rglob("*")) if p.is_file())


# ---- invites: once, 7 days, revoked ----

def test_a_patient_invite_works_once_and_logs_the_person_in(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    out, token = make_invite(doc, pid)
    assert out["link"] == f"{PORTAL_URL}#invite={token}" and len(token) == 43
    assert out["invite"]["status"] == "open" and "token_sha256" not in out["invite"]
    assert (out["emailed"], out["email_error"]) == (False, None)

    phone = anonymous(portal)
    r = phone.post("/api/invite/check", json={"token": token})
    assert r.status_code == 200, r.text
    assert r.json() == {"kind": "patient", "expires_at": out["invite"]["expires_at"], "needs_username": True,
                        "needs_consent": True, "consent_version": CONSENT_VERSION, "min_password": auth.MIN_PASSWORD}
    r = accept(phone, token, "lea")
    assert r.status_code == 200, r.text
    assert r.json() == {"username": "lea", "role": "single", "profiles": [pid], "professional": False}
    assert phone.get("/api/me").json()["username"] == "lea"              # logged in: the cookie is set
    assert phone.get(f"/api/profiles/{pid}").status_code == 200           # straight into the onboarding
    assert login(portal, "lea", PASSWORD).get("/api/me").status_code == 200

    other = anonymous(portal)
    for r in (accept(other, token, "lea2"), other.post("/api/invite/check", json={"token": token})):
        assert r.status_code == 410 and r.json()["status"] == "used", r.text
        assert "ask your clinician for a new one" in r.json()["detail"]
    assert auth.UserStore(portal.home_dir).get("lea2") is None
    [stored] = InviteStore(portal.home_dir).all()
    assert (stored.used_by, stored.profile, stored.created_by) == ("lea", pid, "doc") and stored.used_at


def test_a_link_is_valid_for_7_days(portal, monkeypatch):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    out, token = make_invite(doc, pid)
    created = invites_mod._parse(out["invite"]["created_at"])
    assert invites_mod._parse(out["invite"]["expires_at"]) - created == timedelta(days=INVITE_DAYS) == timedelta(days=7)
    phone = anonymous(portal)
    monkeypatch.setattr(invites_mod, "utcnow", lambda: created + timedelta(days=7) - timedelta(seconds=1))
    assert phone.post("/api/invite/check", json={"token": token}).status_code == 200
    monkeypatch.setattr(invites_mod, "utcnow", lambda: created + timedelta(days=7))
    for r in (phone.post("/api/invite/check", json={"token": token}), accept(phone, token, "lea")):
        assert r.status_code == 410 and r.json()["status"] == "expired", r.text
    assert auth.UserStore(portal.home_dir).patient_login(pid) is None
    assert doc.get(f"/api/profiles/{pid}/invites").json()["invites"][0]["status"] == "expired"


def test_a_link_can_be_revoked(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    out, token = make_invite(doc, pid)
    r = doc.delete(f"/api/invites/{out['invite']['id']}")
    assert r.status_code == 200 and r.json()["invite"]["status"] == "revoked", r.text
    phone = anonymous(portal)
    for r in (phone.post("/api/invite/check", json={"token": token}), accept(phone, token, "lea")):
        assert r.status_code == 410 and r.json()["status"] == "revoked", r.text
    assert doc.delete(f"/api/invites/{out['invite']['id']}").status_code == 409       # revoked already
    assert doc.delete("/api/invites/inv_nothing").status_code == 404
    [e] = events(portal, "invite_revoked")
    assert (e["by"], e["invite"], e["kind"], e["profile"]) == ("doc", out["invite"]["id"], "patient", pid)


def test_a_new_patient_invite_revokes_the_old_one_and_there_is_no_second_patient_login(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    first, old = make_invite(doc, pid)
    _, new = make_invite(doc, pid)
    phone = anonymous(portal)
    r = accept(phone, old, "lea")
    assert r.status_code == 410 and r.json()["status"] == "revoked"
    replaced = [e for e in events(portal, "invite_revoked") if e["invite"] == first["invite"]["id"]]
    assert replaced and replaced[0]["reason"] == "replaced by a new link"
    assert accept(phone, new, "lea").status_code == 200
    r = doc.post(f"/api/profiles/{pid}/invites", json={"kind": "patient"})
    assert r.status_code == 409 and "reset link" in r.json()["detail"]
    with pytest.raises(auth.UserExists):
        auth.UserStore(portal.home_dir).create("lea-again", PASSWORD, "single", [pid])
    # a parent invite is not a patient invite: more than one may be open
    _, a = make_invite(doc, pid, "parent")
    _, b = make_invite(doc, pid, "parent")
    assert {i["status"] for i in doc.get(f"/api/profiles/{pid}/invites").json()["invites"] if i["kind"] == "parent"} == {"open"}


def test_a_login_made_in_between_wins_over_an_open_patient_invite(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    _, token = make_invite(doc, pid)
    auth.UserStore(portal.home_dir).add("lea", "pw-lea-long", "single", [pid])     # the study team, on the command line
    r = accept(anonymous(portal), token, "lea-two")
    assert r.status_code == 409 and r.json()["detail"] == "This person has a login already."
    assert [u.username for u in auth.UserStore(portal.home_dir).all() if u.profiles == [pid]] == ["lea"]
    assert InviteStore(portal.home_dir).all()[0].status() == "open"           # nothing used up


def test_a_username_that_exists_is_refused_and_a_refused_accept_changes_nothing(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    _, token = make_invite(doc, pid)
    auth.UserStore(portal.home_dir).add("Ida", "pw-ida", "multi", [])        # an old login written with a capital
    phone = anonymous(portal)
    for name in ("doc", "mum", "ida"):
        r = accept(phone, token, name)
        assert r.status_code == 409 and "username is taken" in r.json()["detail"], (name, r.text)
    for name in ("", "ab", "Lea", "lea m", "-lea", "a" * 41):
        r = accept(phone, token, name)
        assert r.status_code == 422 and "Username" in r.json()["detail"], (name, r.text)
    r = accept(phone, token, "lea", password="123456789")
    assert r.status_code == 422 and "at least 10 characters" in r.json()["detail"]
    r = accept(phone, token, "lea", consent=False)
    assert r.status_code == 422 and "agree" in r.json()["detail"]
    for version in (None, CONSENT_VERSION - 1, CONSENT_VERSION + 1):
        r = accept(phone, token, "lea", version=version)
        assert r.status_code == 409 and "reload the page" in r.json()["detail"]
    assert auth.UserStore(portal.home_dir).patient_login(pid) is None
    assert ConsentStore(portal.home_dir).all() == [] and not events(portal, "invite_used")
    assert accept(phone, token, "lea").status_code == 200                      # still open


# ---- who makes invites ----

def test_only_assigned_clinicians_make_invites(portal):
    doc, doc2 = login(portal, "doc", "pw-doc"), login(portal, "doc2", "pw-doc2")
    pid = add_person(doc)
    out, _ = make_invite(doc, pid)
    for r in (doc2.post(f"/api/profiles/{pid}/invites", json={"kind": "patient"}),
              doc2.get(f"/api/profiles/{pid}/invites"), doc2.delete(f"/api/invites/{out['invite']['id']}")):
        assert r.status_code == 403, r.text
    # other clinicians see whether there is a login, but no usernames and no buttons
    seen = doc2.get(f"/api/profiles/{pid}/logins").json()
    assert seen == {"patient_login": False, "clinicians": ["doc"],
                    "you": {"assigned": False, "invite_kinds": [], "can_add_clinician": False,
                            "can_remove_self": False, "can_take_on": False}}
    accept(anonymous(portal), make_invite(doc, pid)[1], "lea")
    assert doc2.get(f"/api/profiles/{pid}/logins").json()["patient_login"] is True
    mine = doc.get(f"/api/profiles/{pid}/logins").json()
    assert (mine["patient"], mine["parents"], mine["you"]["invite_kinds"]) == ("lea", [], ["patient", "parent", "reset"])
    # the person: no invites, no logins of others
    lea = login(portal, "lea", PASSWORD)
    for r in (lea.post(f"/api/profiles/{pid}/invites", json={"kind": "parent"}), lea.get(f"/api/profiles/{pid}/invites"),
              lea.get(f"/api/profiles/{pid}/logins"), lea.delete(f"/api/invites/{out['invite']['id']}")):
        assert r.status_code == 403, r.text
    # once assigned, doc2 manages the logins too
    assert doc.post(f"/api/profiles/{pid}/clinicians", json={"username": "doc2"}).status_code == 200
    assert doc2.post(f"/api/profiles/{pid}/invites", json={"kind": "parent"}).status_code == 200
    # clinician invites only on the command line; unknown kinds refused
    for kind in ("clinician", "admin"):
        assert doc.post(f"/api/profiles/{pid}/invites", json={"kind": kind}).status_code == 422
    assert doc.post("/api/profiles/nobody/invites", json={"kind": "patient"}).status_code == 404


def test_a_parent_who_added_a_person_makes_only_their_patient_invite(portal):
    doc, mum = login(portal, "doc", "pw-doc"), login(portal, "mum", "pw-mum")
    kid = add_person(mum, "Tim")
    out, token = make_invite(mum, kid)
    for kind, extra in (("parent", {}), ("reset", {"username": "mum"})):
        r = mum.post(f"/api/profiles/{kid}/invites", json={"kind": kind, **extra})
        assert r.status_code == 403, (kind, r.text)
    assert mum.get(f"/api/profiles/{kid}/logins").json()["you"]["invite_kinds"] == ["patient"]
    # a clinician who is not assigned: nothing; after "Take on" everything, and the parent still sees only the
    # person's own invites
    assert doc.post(f"/api/profiles/{kid}/invites", json={"kind": "patient"}).status_code == 403
    assert doc.post(f"/api/profiles/{kid}/clinicians", json={"username": "doc"}).status_code == 200
    make_invite(doc, kid, "parent")
    assert [i["kind"] for i in mum.get(f"/api/profiles/{kid}/invites").json()["invites"]] == ["patient"]
    parent_invite = next(i for i in doc.get(f"/api/profiles/{kid}/invites").json()["invites"] if i["kind"] == "parent")
    assert mum.delete(f"/api/invites/{parent_invite['id']}").status_code == 403
    assert mum.delete(f"/api/invites/{out['invite']['id']}").status_code == 200
    # nothing for a person someone else added, even one the parent sees
    pid = add_person(doc)
    auth.UserStore(portal.home_dir).grant("mum", pid)
    assert mum.post(f"/api/profiles/{pid}/invites", json={"kind": "patient"}).status_code == 403
    assert mum.get(f"/api/profiles/{pid}/invites").status_code == 403
    # and nothing for one the parent does not see at all
    other = add_person(doc, "Other")
    assert mum.post(f"/api/profiles/{other}/invites", json={"kind": "patient"}).status_code == 404


def test_check_tells_nothing_about_the_person_and_the_token_is_not_stored(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc, "Lea Mueller")
    out, token = make_invite(doc, pid)
    phone = anonymous(portal)
    r = phone.post("/api/invite/check", json={"token": token})
    text = r.text
    for secret in (pid, "Lea", "doc", out["invite"]["id"]):
        assert secret not in text
    stored = json.loads((portal.home_dir / "invites.json").read_text())["invites"][0]
    assert stored["token_sha256"] == hashlib.sha256(token.encode()).hexdigest()
    assert accept(phone, token, "lea").status_code == 200
    everything = home_text(portal)
    assert token not in everything and PASSWORD not in everything
    assert oct((portal.home_dir / "invites.json").stat().st_mode & 0o777) == "0o600"
    assert oct((portal.home_dir / "consent.json").stat().st_mode & 0o777) == "0o600"
    assert oct((portal.home_dir / "audit.jsonl").stat().st_mode & 0o777) == "0o600"
    # the token only ever in a POST body: no route takes it from the address
    assert phone.get(f"/api/invite/check?token={token}").status_code == 405
    assert phone.post(f"/api/invite/check?token={token}").status_code == 422
    for bad in ("", "x", "a" * 43, token[:-1], token + "A", "../" + token):
        r = phone.post("/api/invite/check", json={"token": bad})
        assert r.status_code == 404 and "not valid" in r.json()["detail"], bad


# ---- accept: role, profiles, cookie, consent and log ----

def test_accept_creates_the_right_logins_and_records_consent_and_the_log(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    _, patient = make_invite(doc, pid)
    _, parent = make_invite(doc, pid, "parent")
    clinician, cli_token, _ = InviteStore(portal.home_dir).create("clinician", None, COMMAND_LINE)
    phone, dad_phone, laptop = anonymous(portal), anonymous(portal), anonymous(portal)
    assert accept(phone, patient, "lea").json() == {"username": "lea", "role": "single", "profiles": [pid],
                                                    "professional": False}
    assert accept(dad_phone, parent, "dad").json() == {"username": "dad", "role": "multi", "profiles": [pid],
                                                       "professional": False}
    check = laptop.post("/api/invite/check", json={"token": cli_token}).json()
    assert (check["kind"], check["needs_consent"], check["needs_username"]) == ("clinician", False, True)
    assert accept(laptop, cli_token, "dr-neu", consent=False, version=None).json() == {
        "username": "dr-neu", "role": "multi", "profiles": ["*"], "professional": True}
    for c, name in ((phone, "lea"), (dad_phone, "dad"), (laptop, "dr-neu")):
        assert c.cookies.get(auth.SESSION_COOKIE) and c.get("/api/me").json()["username"] == name
    assert [p["id"] for p in dad_phone.get("/api/profiles").json()] == [pid]
    assert auth.UserStore(portal.home_dir).parents(pid)[0].username == "dad"
    records = ConsentStore(portal.home_dir).all()
    assert [(e["kind"], e["profile"], e["username"], e["role"], e["version"]) for e in records] == [
        ("participant", pid, "lea", "patient", CONSENT_VERSION), ("participant", pid, "dad", "parent", CONSENT_VERSION)]
    assert all(e["at"].endswith("Z") for e in records)
    used = events(portal, "invite_used")
    assert [(e["by"], e["kind"], e.get("profile")) for e in used] == [("lea", "patient", pid), ("dad", "parent", pid),
                                                                      ("dr-neu", "clinician", None)]
    assert [(e["by"], e["kind"]) for e in events(portal, "invite_created")] == [("doc", "patient"), ("doc", "parent")]


def test_the_log_has_who_what_and_when_and_never_tokens_or_passwords(portal):
    box = Outbox()
    doc = login(portal, "doc", "pw-doc", mail_sender=box)
    pid = add_person(doc, under_18=True, guardian_agreed=True)
    out, token = make_invite(doc, pid, email="lea@example.org")
    accept(anonymous(portal), token, "lea")
    _, reset = make_invite(doc, pid, "reset", username="lea")
    accept(anonymous(portal), reset, password="another long password")
    doc.delete(f"/api/profiles/{pid}")
    entries = events(portal)
    assert [e["event"] for e in entries] == ["profile_created", "invite_created", "invite_used", "invite_created",
                                             "invite_used", "password_reset", "profile_deleted"]
    assert all(set(e) >= {"at", "event", "by"} for e in entries)
    assert entries[0] == {**entries[0], "by": "doc", "profile": pid, "under_18": True}
    assert entries[1]["emailed"] is True
    text = (portal.home_dir / "audit.jsonl").read_text()
    for secret in (token, reset, PASSWORD, "another long password", "lea@example.org", "Lea M.",
                   hashlib.sha256(token.encode()).hexdigest()):
        assert secret not in text


# ---- the email ----

class Outbox:
    def __init__(self, fail: Exception | None = None):
        self.sent: list[tuple[str, str, str]] = []
        self.fail = fail

    def send(self, to, subject, text):
        if self.fail:
            raise self.fail
        self.sent.append((to, subject, text))


def test_the_link_can_be_emailed_and_the_address_is_not_stored(portal, monkeypatch):
    box = Outbox()
    doc = login(portal, "doc", "pw-doc", mail_sender=box)
    pid = add_person(doc, "Lea Mueller")
    out, token = make_invite(doc, pid, email=" lea@example.org ")
    assert (out["emailed"], out["email_error"]) == (True, None)
    [(to, subject, text)] = box.sent
    assert to == "lea@example.org" and subject == "Meanwhile: your invite"
    assert out["link"] in text and "study VPN" in text and "works once" in text
    assert "Lea" not in text and pid not in text                    # names nobody
    assert "lea@example.org" not in home_text(portal)
    r = doc.post(f"/api/profiles/{pid}/invites", json={"kind": "patient", "email": "not an address"})
    assert r.status_code == 422
    assert len(InviteStore(portal.home_dir).all()) == 1              # nothing made for a wrong address
    # sending fails: the link is made anyway and shown, the answer says the email did not go out
    failing = login(portal, "doc", "pw-doc", mail_sender=Outbox(fail=OSError("smtp down")))
    out, _ = make_invite(failing, pid, email="lea@example.org")
    assert out["emailed"] is False and out["email_error"].startswith("Not sent: OSError") and out["link"]
    out, _ = make_invite(login(portal, "doc", "pw-doc", mail_sender=Outbox(fail=notify.NotConfigured("x"))), pid,
                         email="lea@example.org")
    assert out["email_error"] == "Not sent: sending email is not set up on the server."
    # without CMN_PORTAL_URL the link is the path alone (the page puts its address in front) and no email goes out
    monkeypatch.delenv("CMN_PORTAL_URL")
    out, token = make_invite(doc, pid, email="lea@example.org")
    assert out["link"] == f"/#invite={token}" and "CMN_PORTAL_URL" in out["email_error"]
    assert len(box.sent) == 1
    reset_subject, reset_text = invites_mod.invite_email("reset", "L", "2026-12-28T10:00:00Z")
    assert reset_subject == "Meanwhile: set a new password" and "28.12.2026, 11:00" in reset_text


# ---- reset links ----

def test_a_reset_link_changes_only_the_password(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    accept(anonymous(portal), make_invite(doc, pid)[1], "lea")
    accept(anonymous(portal), make_invite(doc, pid, "parent")[1], "dad")
    store = auth.UserStore(portal.home_dir)
    for name in ("lea", "dad"):
        before = store.get(name)
        out, token = make_invite(doc, pid, "reset", username=name)
        assert out["invite"]["username"] == name
        check = anonymous(portal).post("/api/invite/check", json={"token": token}).json()
        assert (check["kind"], check["needs_username"], check["needs_consent"]) == ("reset", False, False)
        phone = anonymous(portal)
        r = accept(phone, token, password=f"new password of {name}", consent=False, version=None)
        assert r.status_code == 200 and r.json()["username"] == name, r.text
        after = store.get(name)
        assert replace(after, password_hash="") == replace(before, password_hash="")
        assert after.password_hash != before.password_hash
        assert anonymous(portal).post("/api/login", json={"username": name, "password": PASSWORD}).status_code == 401
        assert login(portal, name, f"new password of {name}")
    assert [e["username"] for e in events(portal, "password_reset")] == ["lea", "dad"]
    assert len(ConsentStore(portal.home_dir).all()) == 2         # the reset asks for no new consent


def test_reset_links_only_for_the_persons_own_logins_and_only_from_assigned_clinicians(portal):
    doc, doc2 = login(portal, "doc", "pw-doc"), login(portal, "doc2", "pw-doc2")
    pid, other = add_person(doc), add_person(doc, "Other")
    accept(anonymous(portal), make_invite(doc, pid)[1], "lea")
    accept(anonymous(portal), make_invite(doc, other)[1], "otto")
    store = auth.UserStore(portal.home_dir)
    store.add("granny", "pw-granny", "multi", ["*"])                  # sees everybody, not a clinician
    store.add("aunt", "pw-aunt", "multi", ["tester"])                 # a parent of someone else
    for name in ("doc", "doc2", "granny", "aunt", "otto", "mum", "nobody", ""):
        r = doc.post(f"/api/profiles/{pid}/invites", json={"kind": "reset", "username": name})
        assert r.status_code == 422 and "Clinicians ask the study team" in r.json()["detail"], name
    r = doc2.post(f"/api/profiles/{pid}/invites", json={"kind": "reset", "username": "lea"})
    assert r.status_code == 403
    # a parent who becomes a clinician after the link was made: the link no longer works, the password stays
    accept(anonymous(portal), make_invite(doc, pid, "parent")[1], "dad")
    _, token = make_invite(doc, pid, "reset", username="dad")
    store.set_professional("dad", True)
    before = store.get("dad").password_hash
    r = accept(anonymous(portal), token, password="taking over dad")
    assert r.status_code == 410 and store.get("dad").password_hash == before
    # a new reset link for the same login revokes the open one
    _, first = make_invite(doc, pid, "reset", username="lea")
    _, second = make_invite(doc, pid, "reset", username="lea")
    assert accept(anonymous(portal), first, password="first new password").json()["status"] == "revoked"
    assert accept(anonymous(portal), second, password="second new password").status_code == 200


# ---- assigned clinicians (3.9) ----

def test_assigned_clinicians_add_others_and_take_themselves_off_but_not_the_last(portal):
    doc, doc2, mum = login(portal, "doc", "pw-doc"), login(portal, "doc2", "pw-doc2"), login(portal, "mum", "pw-mum")
    pid = add_person(doc)
    assert ProfileStore(portal).get(pid).clinicians == ["doc"]           # whoever adds a person as a clinician
    r = doc.delete(f"/api/profiles/{pid}/clinicians/doc")
    assert r.status_code == 409 and "only clinician" in r.json()["detail"]
    assert doc.get(f"/api/profiles/{pid}/logins").json()["you"]["can_remove_self"] is False
    assert doc.get("/api/clinicians").json() == {"clinicians": ["doc", "doc2"]}
    assert doc.post(f"/api/profiles/{pid}/clinicians", json={"username": "mum"}).status_code == 422   # no clinician
    assert doc2.post(f"/api/profiles/{pid}/clinicians", json={"username": "doc2"}).status_code == 409  # has one
    r = doc.post(f"/api/profiles/{pid}/clinicians", json={"username": "doc2"})
    assert r.status_code == 200 and r.json() == {"clinicians": ["doc", "doc2"]}
    assert doc.post(f"/api/profiles/{pid}/clinicians", json={"username": "doc2"}).status_code == 409   # already
    assert doc2.delete(f"/api/profiles/{pid}/clinicians/doc").status_code == 403    # only yourself
    r = doc.delete(f"/api/profiles/{pid}/clinicians/doc")
    assert r.status_code == 200 and r.json() == {"clinicians": ["doc2"]}
    assert doc.delete(f"/api/profiles/{pid}/clinicians/doc").status_code == 409    # not assigned any more
    assert doc.post(f"/api/profiles/{pid}/invites", json={"kind": "patient"}).status_code == 403
    for r in (mum.get("/api/clinicians"), mum.post(f"/api/profiles/{pid}/clinicians", json={"username": "mum"})):
        assert r.status_code == 403
    assert [(e["event"], e["by"], e["username"]) for e in events(portal) if e["event"].startswith("clinician_")] == [
        ("clinician_added", "doc", "doc2"), ("clinician_removed", "doc", "doc")]


def test_take_on_works_only_while_a_person_has_no_clinician(portal):
    doc, mum = login(portal, "doc", "pw-doc"), login(portal, "mum", "pw-mum")
    kid = add_person(mum, "Tim")
    assert doc.get(f"/api/profiles/{kid}/logins").json()["you"]["can_take_on"] is True
    assert mum.get(f"/api/profiles/{kid}/logins").json()["you"]["can_take_on"] is False
    assert doc.post(f"/api/profiles/{kid}/clinicians", json={"username": "doc2"}).status_code == 403  # only yourself
    # two clinicians press "Take on" at the same moment: one of them gets the person
    clients = [login(portal, "doc", "pw-doc"), login(portal, "doc2", "pw-doc2")]
    start = threading.Barrier(2)

    def take(i):
        start.wait(10)
        return clients[i].post(f"/api/profiles/{kid}/clinicians", json={"username": ["doc", "doc2"][i]}).status_code
    with ThreadPoolExecutor(2) as ex:
        codes = sorted(ex.map(take, range(2)))
    assert codes == [200, 409]
    [who] = ProfileStore(portal).get(kid).clinicians
    assert [e.get("taken_on") for e in events(portal, "clinician_added")] == [True]
    assert login(portal, who, f"pw-{who}").get(f"/api/profiles/{kid}/logins").json()["you"]["can_take_on"] is False


def test_a_clinician_switched_to_assigned_sees_only_their_people_everywhere(portal):
    store, users = ProfileStore(portal), auth.UserStore(portal.home_dir)
    users.set_access("doc2", "assigned")
    assert users.get("doc2").profiles == [] and users.get("doc2").access == "assigned"
    doc, doc2 = login(portal, "doc", "pw-doc"), login(portal, "doc2", "pw-doc2")
    # the portal
    assert doc2.get("/api/profiles").json() == []
    assert doc2.get("/api/profiles/tester").status_code == 404
    pid = add_person(doc)
    assert doc2.get(f"/api/profiles/{pid}").status_code == 404
    doc.post(f"/api/profiles/{pid}/clinicians", json={"username": "doc2"})
    assert [p["id"] for p in doc2.get("/api/profiles").json()] == [pid]    # sees a new one once assigned
    assert doc2.get(f"/api/profiles/{pid}").status_code == 200
    # a person they add themselves: assigned, and no entry in their own list (taking themselves off hides them again)
    own = add_person(doc2, "Own")
    assert store.get(own).clinicians == ["doc2"] and users.get("doc2").profiles == []
    # the emails
    notifier = notify.Notifier(portal, sender=Outbox(), timeline=lambda p: {"days": [], "observed": {"flags": []}},
                               log=lambda line: None)
    assert notifier.people(users.get("doc2")) == []                       # pid and own have no source yet
    store.update("tester", lambda p: replace(p, clinicians=["doc2"]))
    assert [p.id for p in notifier.people(users.get("doc2"))] == ["tester"]
    assert [p.id for p in notifier.people(users.get("doc"))] == ["tester"]
    # the assistant goes through the same check
    AssistantConfig(portal.home_dir).save(True, "claude-test", "sk-test")
    ask = {"messages": [{"role": "user", "content": "Sleep?"}]}
    store.update("tester", lambda p: replace(p, clinicians=[]))
    assert doc2.post("/api/profiles/tester/assistant", json=ask).status_code == 404
    store.update("tester", lambda p: replace(p, clinicians=["doc2"]))
    assert doc2.post("/api/profiles/tester/assistant", json=ask).status_code != 404
    # parents and the person are not switched; switched back, the clinician sees everybody
    with pytest.raises(ValueError):
        users.set_access("mum", "assigned")
    users.set_access("doc2", "all")
    assert {p["id"] for p in doc2.get("/api/profiles").json()} == {"tester", pid, own}


def test_the_device_list_names_only_people_the_login_sees(portal):
    store = ProfileStore(portal)
    store.upsert(Profile("lea", "Lea M.", DS, all_devices=False, devices=[Device("10.42.1.21", "Lea's phone")]))
    auth.UserStore(portal.home_dir).set_access("doc2", "assigned")
    doc, doc2 = login(portal, "doc", "pw-doc"), login(portal, "doc2", "pw-doc2")
    [mine] = [d for d in doc.get(f"/api/sources/{DS}/devices").json() if d["ip"] == "10.42.1.21"]
    assert (mine["assigned_to"], mine["label"]) == (["Lea M."], "Lea's phone")
    [theirs] = [d for d in doc2.get(f"/api/sources/{DS}/devices").json() if d["ip"] == "10.42.1.21"]
    assert theirs["assigned_to"] == ["another person"] and "Lea" not in json.dumps(theirs)


def test_assignment_counts_only_for_clinicians():
    p = Profile("p23456", "Lea M.", "", clinicians=["doc", "mum", "lea"])
    assert auth.User("doc", "multi", [], professional=True).can_see(p)
    assert not auth.User("mum", "multi", []).can_see(p)                      # a parent sees their own list only
    assert not auth.User("lea", "single", ["other"]).can_see(p)
    assert not auth.User("doc3", "multi", [], professional=True).can_see(p)


# ---- under 18 ----

def test_under_18_needs_the_confirmation_and_records_who_and_when(portal):
    doc, mum = login(portal, "doc", "pw-doc"), login(portal, "mum", "pw-mum")
    before = [p.id for p in ProfileStore(portal).all()]
    r = doc.post("/api/profiles", json={"name": "Tim", "under_18": True})
    assert r.status_code == 422 and r.json()["detail"] == "Under 18: please confirm that the parents agreed to taking part."
    r = mum.post("/api/profiles", json={"name": "Tim", "under_18": True, "guardian_agreed": False})
    assert r.status_code == 422 and "parent or legal guardian" in r.json()["detail"]
    assert [p.id for p in ProfileStore(portal).all()] == before and ConsentStore(portal.home_dir).all() == []
    a = add_person(doc, "Tim", under_18=True, guardian_agreed=True)
    b = add_person(mum, "Tia", under_18=True, guardian_agreed=True)
    add_person(doc, "Adult")                                       # over 18: no entry
    entries = ConsentStore(portal.home_dir).all()
    assert [(e["kind"], e["profile"], e["by"], e["as"]) for e in entries] == [
        ("guardian", a, "doc", "clinician"), ("guardian", b, "mum", "parent")]
    assert all(e["at"].endswith("Z") for e in entries)
    # the patient still agrees on the invite page
    accept(anonymous(portal), make_invite(doc, a)[1], "tim")
    assert [e["kind"] for e in ConsentStore(portal.home_dir).for_profile(a)] == ["guardian", "participant"]


def test_deleting_a_person_revokes_their_open_links_and_keeps_the_consent_records(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc, under_18=True, guardian_agreed=True)
    _, token = make_invite(doc, pid)
    assert doc.delete(f"/api/profiles/{pid}").json()["ok"] is True
    r = accept(anonymous(portal), token, "lea")
    assert r.status_code == 410 and r.json()["status"] == "revoked"
    assert [e["kind"] for e in ConsentStore(portal.home_dir).all()] == ["guardian"]
    assert [e["event"] for e in events(portal)][-2:] == ["profile_deleted", "invite_revoked"]


# ---- the limit on failed attempts (ratelimit.py), shared with the login ----

class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def limited(s):
    app = create_app(s)
    clock = Clock()
    app.state.failure_limit = ratelimit.FailureLimit(clock=clock)
    app.state.invite_limit = ratelimit.FailureLimit(max_failures=api_mod.INVITE_SHARED_MAX_FAILURES, clock=clock)
    return TestClient(app), clock, app.state.failure_limit


def test_unknown_tokens_count_per_address_like_failed_logins(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    _, token = make_invite(doc, pid)
    c, clock, limit = limited(portal)
    a, b = {"X-Forwarded-For": PHONE_A}, {"X-Forwarded-For": PHONE_B}
    for i in range(ratelimit.MAX_FAILURES):
        route = "/api/invite/check" if i % 2 else "/api/invite/accept"
        body = {"token": "x" * 43} if i % 2 else {"token": "x" * 43, "username": "lea", "password": PASSWORD}
        assert c.post(route, json=body, headers=a).status_code == 404
    for r in (c.post("/api/invite/check", json={"token": token}, headers=a), accept(c, token, "lea", headers=a),
              c.post("/api/login", json={"username": "doc", "password": "pw-doc"}, headers=a)):
        assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0, r.text   # refused before the token is read
    assert InviteStore(portal.home_dir).all()[0].status() == "open"
    assert c.post("/api/invite/check", json={"token": token}, headers=b).status_code == 200   # another phone: fine
    assert limit.keys() == [f"addr:{PHONE_A}"]
    clock.now += ratelimit.WINDOW_SECONDS + 1
    assert accept(c, token, "lea", headers=a).status_code == 200


def test_failed_logins_and_unknown_tokens_share_one_count(portal):
    c, _, limit = limited(portal)
    a = {"X-Forwarded-For": PHONE_A}
    half = ratelimit.MAX_FAILURES // 2
    for _ in range(half):
        assert c.post("/api/login", json={"username": "doc", "password": "wrong"}, headers=a).status_code == 401
    for _ in range(ratelimit.MAX_FAILURES - half):
        assert c.post("/api/invite/check", json={"token": "y" * 43}, headers=a).status_code == 404
    assert c.post("/api/invite/check", json={"token": "y" * 43}, headers=a).status_code == 429
    assert c.post("/api/login", json={"username": "doc", "password": "pw-doc"}, headers=a).status_code == 429


def test_without_the_header_invite_attempts_share_one_key_with_a_larger_limit(portal):
    """Alex on PR 96: ten cut-off links must not lock every invite page that arrives without X-Forwarded-For."""
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    c, _, limit = limited(portal)
    shared = c.app.state.invite_limit
    _, token = make_invite(doc, pid)
    for _ in range(ratelimit.MAX_FAILURES + 5):
        assert c.post("/api/invite/check", json={"token": "z" * 43}).status_code == 404
    assert c.post("/api/invite/check", json={"token": token}).status_code == 200          # not locked yet
    assert c.post("/api/invite/check", json={"token": "z" * 43}, headers={"X-Forwarded-For": PHONE_A}).status_code == 404
    assert limit.keys() == [f"addr:{PHONE_A}"] and shared.keys() == ["name:(invite)"]
    assert c.post("/api/login", json={"username": "doc", "password": "pw-doc"}).status_code == 200   # the login apart
    for _ in range(api_mod.INVITE_SHARED_MAX_FAILURES - ratelimit.MAX_FAILURES - 5):
        assert c.post("/api/invite/check", json={"token": "z" * 43}).status_code == 404
    assert c.post("/api/invite/check", json={"token": token}).status_code == 429          # its own limit, still one
    # a known link, also a used one, is no guess and counts as nothing
    accept(c, token, "lea", headers={"X-Forwarded-For": PHONE_B})
    for _ in range(ratelimit.MAX_FAILURES + 1):
        assert c.post("/api/invite/check", json={"token": token}, headers={"X-Forwarded-For": PHONE_B}).status_code == 410
    assert f"addr:{PHONE_B}" not in limit.keys()


# ---- the command line (3.7) ----

def cli(s, module, *args, stdin=None):
    return subprocess.run([sys.executable, "-m", f"cmn_frontend.{module}", *args],
                          env={**cli_env(s), "CMN_PORTAL_URL": PORTAL_URL}, cwd=BACKEND, input=stdin,
                          capture_output=True, text=True, timeout=120)


def link_token(out: str) -> str:
    [line] = [x for x in out.splitlines() if "#invite=" in x]
    assert line.startswith(PORTAL_URL + "#invite=")
    return line.split("#invite=", 1)[1]


def test_users_invite_prints_a_clinician_link(portal):
    r = cli(portal, "users", "invite", "--role", "multi")
    assert r.returncode != 0 and "--role multi --professional" in r.stderr
    r = cli(portal, "users", "invite", "--role", "single", "--professional")
    assert r.returncode != 0
    r = cli(portal, "users", "invite", "--role", "multi", "--professional")
    assert r.returncode == 0, r.stderr
    assert "works once until" in r.stdout
    token = link_token(r.stdout)
    assert token not in home_text(portal)
    r = accept(anonymous(portal), token, "dr-neu", consent=False, version=None)
    assert r.json() == {"username": "dr-neu", "role": "multi", "profiles": ["*"], "professional": True}
    [created] = events(portal, "invite_created")
    assert (created["by"], created["kind"]) == (COMMAND_LINE, "clinician")


def test_users_reset_prints_a_link_also_for_clinicians(portal):
    assert cli(portal, "users", "reset", "nobody").returncode != 0
    r = cli(portal, "users", "reset", "doc")
    assert r.returncode == 0, r.stderr
    token = link_token(r.stdout)
    assert accept(anonymous(portal), token, password="doc's new password").json()["username"] == "doc"
    assert login(portal, "doc", "doc's new password")
    assert [(e["by"], e["username"]) for e in events(portal, "password_reset")] == [("doc", "doc")]


def test_users_add_asks_before_it_replaces_a_login(portal):
    store = auth.UserStore(portal.home_dir)
    before = store.get("doc")
    r = cli(portal, "users", "add", "doc", "--role", "single", "--profile", "tester", "--password-stdin",
            stdin="a new password\n")
    assert r.returncode != 0 and "add --replace" in r.stderr
    assert store.get("doc") == before
    r = cli(portal, "users", "add", "anna", "--role", "single", "--profile", "tester", "--password-stdin",
            stdin="short\n")
    assert r.returncode != 0 and "at least 10 characters" in r.stderr and store.get("anna") is None
    r = cli(portal, "users", "add", "doc", "--role", "multi", "--profiles", "all", "--professional", "--replace",
            "--password-stdin", stdin="a new password\n")
    assert r.returncode == 0 and "replaced doc" in r.stdout, r.stderr
    assert login(portal, "doc", "a new password")


def test_users_access_and_profiles_assign_on_the_command_line(portal):
    r = cli(portal, "users", "access", "doc2", "assigned")
    assert r.returncode == 0 and "sees the people assigned to them" in r.stdout, r.stderr
    assert "assigned" in cli(portal, "users", "list").stdout.splitlines()[1]
    assert cli(portal, "users", "access", "mum", "assigned").returncode != 0
    assert cli(portal, "profiles", "assign", "tester", "mum").returncode == 1        # no clinician
    assert cli(portal, "profiles", "assign", "nobody", "doc2").returncode == 1
    r = cli(portal, "profiles", "assign", "tester", "doc2")
    assert r.returncode == 0 and "tester: clinicians doc2" in r.stdout, r.stderr
    assert cli(portal, "profiles", "assign", "tester", "doc2").returncode == 1       # already
    assert [p["id"] for p in login(portal, "doc2", "pw-doc2").get("/api/profiles").json()] == ["tester"]
    r = cli(portal, "users", "remove", "doc2")
    assert "still assigned as clinician to: tester" in r.stdout
    r = cli(portal, "profiles", "unassign", "tester", "doc2")      # the study team may take off the last one
    assert r.returncode == 0 and "none" in r.stdout, r.stderr
    assert cli(portal, "profiles", "unassign", "tester", "doc2").returncode == 1
    assert ProfileStore(portal).get("tester").clinicians == []
    assert [(e["event"], e["by"]) for e in events(portal)] == [
        ("access_changed", COMMAND_LINE), ("clinician_added", COMMAND_LINE), ("login_removed", COMMAND_LINE),
        ("clinician_removed", COMMAND_LINE)]
    r = cli(portal, "users", "access", "doc", "all")
    assert r.returncode == 0


# ---- after Alex's review of PR 96 ----

def test_a_parents_login_is_reset_only_by_a_clinician_assigned_to_all_its_people(portal):
    """Alex's case: mum covers a and b, dr-x is assigned to a only. A reset link for mum would let dr-x log in as mum
    and open b, also when dr-x sees b anyway through `*`."""
    doc, doc2 = login(portal, "doc", "pw-doc"), login(portal, "doc2", "pw-doc2")
    a, b = add_person(doc, "A"), add_person(doc2, "B")
    users = auth.UserStore(portal.home_dir)
    users.add("dad", "pw-dad-long", "multi", [a, b])
    r = doc.post(f"/api/profiles/{a}/invites", json={"kind": "reset", "username": "dad"})
    assert r.status_code == 403 and "study team" in r.json()["detail"], r.text
    assert doc.get(f"/api/profiles/{a}/logins").json()["reset_for"] == []
    users.set_access("doc", "assigned")                     # with "assigned only": the same
    assert doc.post(f"/api/profiles/{a}/invites", json={"kind": "reset", "username": "dad"}).status_code == 403
    users.set_access("doc", "all")
    # assigned to both: allowed; a deleted person in the login's list does not count
    doc2.post(f"/api/profiles/{b}/clinicians", json={"username": "doc"})
    assert doc.get(f"/api/profiles/{a}/logins").json()["reset_for"] == ["dad"]
    _, token = make_invite(doc, a, "reset", username="dad")
    # checked again on accept: doc took themselves off b after making the link
    doc.delete(f"/api/profiles/{b}/clinicians/doc")
    before = users.get("dad").password_hash
    r = accept(anonymous(portal), token, password="taking over dad")
    assert r.status_code == 410 and users.get("dad").password_hash == before
    doc2.delete(f"/api/profiles/{b}")
    _, token = make_invite(doc, a, "reset", username="dad")
    assert accept(anonymous(portal), token, password="dad's new password").status_code == 200


def test_take_on_a_person_whose_stored_profile_no_longer_validates_is_a_422(portal):
    """Alex on PR 96: update() validates the whole profile; its source can be gone."""
    store = ProfileStore(portal)
    store.upsert(Profile("old", "Old", DS))
    (portal.processed_dir / DS).rename(portal.processed_dir / "gw_moved_a")         # the dataset is gone
    doc = login(portal, "doc", "pw-doc")
    r = doc.post("/api/profiles/old/clinicians", json={"username": "doc"})
    assert r.status_code == 422 and "unknown source" in r.json()["detail"], r.text
    assert store.get("old").clinicians == []


def test_a_new_password_or_a_new_login_with_the_same_name_ends_the_old_sessions(portal):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    accept(anonymous(portal), make_invite(doc, pid)[1], "lea")
    phone, laptop = login(portal, "lea", PASSWORD), login(portal, "lea", PASSWORD)
    _, token = make_invite(doc, pid, "reset", username="lea")
    fresh = anonymous(portal)
    assert accept(fresh, token, password="lea's new password").status_code == 200
    for c in (phone, laptop):
        assert c.get("/api/me").status_code == 401                # logged out by the reset
    assert fresh.get("/api/me").json()["username"] == "lea"      # the one who set it is logged in
    # the login is removed, and somebody new picks the same name on another invite
    users = auth.UserStore(portal.home_dir)
    old = login(portal, "lea", "lea's new password")
    users.remove("lea")
    _, token = make_invite(doc, pid)
    assert accept(anonymous(portal), token, "lea").status_code == 200
    assert old.get("/api/me").status_code == 401
    # a session from before the stamp (and a forged stamp) is refused: everybody logs in once after the update
    plain = auth.make_session(portal.home_dir, "doc")
    forged = auth.make_session(portal.home_dir, "doc", stamp="0" * 16)
    for token in (plain, forged):
        c = anonymous(portal)
        c.cookies.set(auth.SESSION_COOKIE, token)
        assert c.get("/api/me").status_code == 401
    assert login(portal, "doc", "pw-doc").get("/api/me").status_code == 200
    # other changes to a login keep its sessions
    users.set_professional("doc", True)
    users.grant("doc", pid)
    assert doc.get("/api/me").status_code == 200


def test_trying_usernames_on_an_invite_counts_as_failed_attempts(portal):
    """Alex on PR 96: with their own link anybody could find out which usernames exist, as often as they like."""
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    _, token = make_invite(doc, pid)
    c, _, limit = limited(portal)
    a = {"X-Forwarded-For": PHONE_A}
    taken = ["doc", "doc2", "mum"]
    for i in range(ratelimit.MAX_FAILURES):
        r = accept(c, token, taken[i % 3], headers=a)
        assert r.status_code == 409, r.text
    r = accept(c, token, "lea", headers=a)
    assert r.status_code == 429                                 # refused before the name is looked at
    for r in (accept(c, token, "lea", password="short", headers={"X-Forwarded-For": PHONE_B}),
              accept(c, token, "Lea", headers={"X-Forwarded-For": PHONE_B})):
        assert r.status_code == 422                             # a wrong input of your own is no guess
    assert limit.keys() == [f"addr:{PHONE_A}"]
    assert accept(c, token, "lea", headers={"X-Forwarded-For": PHONE_B}).status_code == 200


def test_a_reset_for_a_login_removed_at_the_same_moment_is_a_410(portal, monkeypatch):
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    accept(anonymous(portal), make_invite(doc, pid)[1], "lea")
    _, token = make_invite(doc, pid, "reset", username="lea")

    def removed(self, username, password):
        raise KeyError(username)
    monkeypatch.setattr(auth.UserStore, "set_password", removed)
    r = accept(anonymous(portal), token, password="lea's new password")
    assert r.status_code == 410 and r.json()["status"] == "revoked"
    assert InviteStore(portal.home_dir).find(token).status() == "open"


def test_switching_to_assigned_keeps_the_people_listed_by_id(portal):
    users = auth.UserStore(portal.home_dir)
    users.add("dr-list", "pw", "multi", ["tester", "*"], professional=True)
    assert users.set_access("dr-list", "assigned").profiles == ["tester"]
    r = cli(portal, "users", "access", "dr-list", "assigned")
    assert r.returncode == 0 and "still the ones in their own list: tester" in r.stdout, r.stderr
    assert "assigned + tester" in cli(portal, "users", "list").stdout
    assert [p["id"] for p in login(portal, "dr-list", "pw").get("/api/profiles").json()] == ["tester"]
    assert users.set_access("dr-list", "all").profiles == ["*"]


def test_the_command_line_logs_logins_it_adds_replaces_removes_and_switches(portal):
    def add(*args):
        return cli(portal, "users", "add", *args, "--password-stdin", stdin="a long password\n")
    assert add("anna", "--role", "single", "--profile", "tester").returncode == 0
    assert add("anna", "--role", "multi", "--profiles", "all", "--replace").returncode == 0
    assert cli(portal, "users", "professional", "anna", "on").returncode == 0
    assert cli(portal, "users", "remove", "anna").returncode == 0
    assert cli(portal, "users", "remove", "anna").stdout.strip() == "no such user"
    got = [(e["event"], e["by"], e["username"]) for e in events(portal)]
    assert got == [("login_added", COMMAND_LINE, "anna"), ("login_replaced", COMMAND_LINE, "anna"),
                   ("professional_changed", COMMAND_LINE, "anna"), ("login_removed", COMMAND_LINE, "anna")]
    first, second, switched = events(portal)[:3]
    assert (first["role"], first["profiles"], first["professional"]) == ("single", ["tester"], False)
    assert (second["role"], second["profiles"]) == ("multi", ["*"])
    assert switched["professional"] is True
    assert "a long password" not in (portal.home_dir / "audit.jsonl").read_text()


def test_the_login_matches_the_username_ignoring_case(portal):
    """Alex on PR 96: a phone that writes Lea for lea got a 401 that counted toward the lockout."""
    doc = login(portal, "doc", "pw-doc")
    pid = add_person(doc)
    accept(anonymous(portal), make_invite(doc, pid)[1], "lea")
    c = anonymous(portal)
    r = c.post("/api/login", json={"username": " Lea ", "password": PASSWORD})
    assert r.status_code == 200 and r.json()["username"] == "lea"
    assert c.get("/api/me").json()["username"] == "lea"
    # two old logins that differ only in case: each only as written
    users = auth.UserStore(portal.home_dir)
    users.add("Anna", "pw-big-anna", "multi", [])
    users.add("anna", "pw-small-anna", "multi", [])
    assert anonymous(portal).post("/api/login", json={"username": "ANNA", "password": "pw-big-anna"}).status_code == 401
    assert login(portal, "Anna", "pw-big-anna").get("/api/me").json()["username"] == "Anna"
    # without X-Forwarded-For the failures count under the lowercase name, whatever the case
    c, _, limit = limited(portal)
    for name in ("Doc", "DOC", "doc", "dOc"):
        assert c.post("/api/login", json={"username": name, "password": "wrong"}).status_code == 401
    assert limit.keys() == ["name:doc"]
