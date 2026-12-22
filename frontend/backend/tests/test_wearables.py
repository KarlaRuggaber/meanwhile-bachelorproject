"""Fitbit sleep through the Google Health API (wearables.py, process/Wearables.md). Google is faked: no network."""

from __future__ import annotations

import json
import stat
from datetime import date, datetime, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from cmn_frontend import auth, wearables as W
from cmn_frontend.api import create_app

from fixtures import make_run

NOW = datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)
CFG = W.GoogleConfig(client_id="cid", client_secret="secret",
                     redirect_uri="https://portal.example/api/wearables/google/callback")


def point(end_day: str, start: str, end: str, offset: str = "3600s", main: bool = True, nap: bool = False,
          name: str = "n1", stages=None, summary=None, edited: bool = False):
    y, m, d = (int(x) for x in end_day.split("-"))
    return {
        "name": f"users/me/dataTypes/sleep/dataPoints/{name}",
        "dataSource": {"device": {"displayName": "Charge 6"}, "platform": "FITBIT"},
        "sleep": {
            "interval": {"startTime": start, "startUtcOffset": offset, "endTime": end, "endUtcOffset": offset,
                         "civilEndTime": {"date": {"year": y, "month": m, "day": d}}},
            "type": "STAGES",
            "stages": stages or [],
            "metadata": {"stagesStatus": "SUCCEEDED", "processed": True, "mainSleep": main, "nap": nap,
                         "manuallyEdited": edited},
            "summary": summary or {"minutesInSleepPeriod": "430", "minutesAsleep": "400", "minutesAwake": "30",
                                   "minutesToFallAsleep": "0", "minutesAfterWakeUp": "0",
                                   "stagesSummary": [{"type": "AWAKE", "minutes": "30", "count": "4"}]},
        },
    }


class FakeGoogle:
    """Token, identity, reconcile and revoke endpoints, with scripted answers."""

    def __init__(self, points=(), scope=W.SCOPE_SLEEP, linked=True):
        self.points = list(points)
        self.scope = scope
        self.linked = linked
        self.calls: list[tuple[str, str, dict]] = []
        self.refresh_error: str | None = None
        self.api_status: list[int] = []        # statuses to answer before a 200 on the data endpoint
        self.revoked: list[str] = []
        self.revoke_status = 200
        self.api_body: dict = {"error": {"message": "slow down"}}
        self.on_refresh = None                 # called while Google "renews" a token (to interleave a disconnect)
        self.page = 2

    def __call__(self, method, url, *, headers=None, data=None, timeout=30):
        self.calls.append((method, url, dict(data or {})))
        if url == W.TOKEN_URL:
            if data["grant_type"] == "authorization_code":
                return 200, {"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3599,
                             "scope": self.scope}
            if self.on_refresh:
                self.on_refresh()
            if self.refresh_error:
                return 400, {"error": self.refresh_error}
            return 200, {"access_token": "at-2", "expires_in": 3599, "scope": self.scope}
        if url == W.REVOKE_URL:
            self.revoked.append(data["token"])
            return self.revoke_status, {}
        if url.endswith("/users/me/identity"):
            return (200, {"healthUserId": "x"}) if self.linked else (400, {"error": {"status": "FAILED_PRECONDITION",
                                                                                     "details": [{"reason": "ACCOUNT_NOT_LINKED"}]}})
        if ":reconcile" in url:
            if self.api_status:
                return self.api_status.pop(0), self.api_body
            q = parse_qs(urlparse(url).query)
            i = int(q.get("pageToken", ["0"])[0])
            chunk = self.points[i:i + self.page]
            nxt = str(i + self.page) if i + self.page < len(self.points) else ""
            return 200, {"dataPoints": chunk, "nextPageToken": nxt}
        return 404, {}

    def data_calls(self):
        return [c for c in self.calls if ":reconcile" in c[1]]


def service(tmp_path, google, sync_now=False):
    return W.Wearables(tmp_path / "home", CFG, http=google, sleep=lambda s: None,
                       background=(lambda f: f()) if sync_now else (lambda f: None))


def connect(w, pid="robin", share=None):
    url, state = w.start(pid, "robin", share, now=NOW)
    return w.finish(state, "code-1", state, now=NOW), url


# ---- normalising ----

def test_a_night_in_local_minutes_from_the_midnight_it_ends_on():
    n = W.normalize(point("2026-12-17", "2026-12-16T23:40:00Z", "2026-12-17T06:10:30.123456789Z",
                          stages=[{"startTime": "2026-12-16T23:40:00Z", "endTime": "2026-12-17T01:00:00Z", "type": "LIGHT"},
                                  {"startTime": "2026-12-17T02:00:00Z", "endTime": "2026-12-17T02:10:00Z", "type": "AWAKE"}]))
    assert n["date"] == "2026-12-17"
    assert n["start_min"] == 40.0 and n["end_min"] == 430.5        # 00:40 and 07:10:30 local (UTC+1)
    assert n["start"] == "2026-12-17T00:40:00+01:00"
    assert n["stages"] == [[40.0, 120.0, "LIGHT"], [180.0, 190.0, "AWAKE"]]
    assert (n["minutes_asleep"], n["minutes_awake"], n["awake_count"]) == (400, 30, 4)
    assert n["minutes_to_fall_asleep"] is None          # 0 on automatic logs means "not known"
    assert n["device"] == "Charge 6" and n["main_sleep"]


def test_going_to_bed_before_midnight_is_negative_and_an_edited_latency_is_kept():
    n = W.normalize(point("2026-12-17", "2026-12-16T21:30:00Z", "2026-12-17T05:00:00Z", edited=True,
                          summary={"minutesToFallAsleep": "0"}))
    assert n["start_min"] == -90.0 and n["minutes_to_fall_asleep"] == 0


def test_naps_are_skipped_and_the_main_sleep_wins():
    nap = point("2026-12-17", "2026-12-17T13:00:00Z", "2026-12-17T13:40:00Z", nap=True, main=False, name="nap")
    short = point("2026-12-17", "2026-12-17T04:00:00Z", "2026-12-17T05:00:00Z", main=False, name="short")
    main = point("2026-12-17", "2026-12-16T23:00:00Z", "2026-12-17T03:00:00Z", main=True, name="main")
    assert W.normalize(nap) is None
    assert W.main_nights([nap, short, main])["2026-12-17"]["id"].endswith("main")
    assert W.main_nights([short])["2026-12-17"]["id"].endswith("short")     # none marked: the longest


# ---- the short form for the quiet-window chart (process/FitbitQuietChart.md) ----

def chart(end_day, start, end, offset="3600s", stages=None):
    return W.chart_night(W.normalize(point(end_day, start, end, offset=offset, stages=stages)))


def test_a_night_in_switzerland_is_drawn_as_it_is_with_its_longer_awake_parts_only():
    c = chart("2026-12-17", "2026-12-16T22:40:00Z", "2026-12-17T06:10:00Z",
              stages=[{"startTime": "2026-12-17T01:00:00Z", "endTime": "2026-12-17T01:12:00Z", "type": "AWAKE"},
                      {"startTime": "2026-12-17T03:00:00Z", "endTime": "2026-12-17T03:02:00Z", "type": "AWAKE"},
                      {"startTime": "2026-12-17T03:02:00Z", "endTime": "2026-12-17T04:00:00Z", "type": "DEEP"}])
    assert (c["date"], c["start_min"], c["end_min"]) == ("2026-12-17", -20, 430)       # 23:40 to 07:10
    assert c["awake"] == [[120, 132]]                                                  # 02:00-02:12, not the 2 min
    assert c["minutes_asleep"] == 400 and c["awake_count"] == 4 and c["pending"] is False
    assert not {"stages", "short_awakenings", "device", "id", "start", "end"} & set(c)  # only the short form


def test_the_chart_draws_every_awake_part_the_comparison_only_the_wakings():
    # review of PR 84: touching awake stages merged, RESTLESS counted, then 5 minutes or more (waking_episodes)
    c = chart("2026-12-17", "2026-12-16T22:40:00Z", "2026-12-17T06:10:00Z",
              stages=[{"startTime": "2026-12-17T00:00:00Z", "endTime": "2026-12-17T00:03:00Z", "type": "AWAKE"},
                      {"startTime": "2026-12-17T00:03:00Z", "endTime": "2026-12-17T00:06:00Z", "type": "AWAKE"},
                      {"startTime": "2026-12-17T02:00:00Z", "endTime": "2026-12-17T02:07:00Z", "type": "RESTLESS"},
                      {"startTime": "2026-12-17T04:00:00Z", "endTime": "2026-12-17T04:03:00Z", "type": "AWAKE"},
                      {"startTime": "2026-12-17T06:05:00Z", "endTime": "2026-12-17T06:10:00Z", "type": "AWAKE"}])
    # not the 3 min alone; the lying awake at the end too (review of PR 84, second comment)
    assert c["awake"] == [[60, 66], [180, 187], [425, 430]]
    n = W.normalize(point("2026-12-17", "2026-12-16T22:40:00Z", "2026-12-17T06:10:00Z",
                          stages=[{"startTime": "2026-12-16T22:40:00Z", "endTime": "2026-12-16T23:05:00Z", "type": "AWAKE"},
                                  {"startTime": "2026-12-17T00:00:00Z", "endTime": "2026-12-17T00:06:00Z", "type": "AWAKE"}]))
    assert W.chart_night(n)["awake"] == [[-20, 5], [60, 66]]         # lying awake before falling asleep, drawn
    assert [list(e) for e in W.waking_episodes(n)] == [[60, 66]]     # but no waking for the comparison


def test_summer_time_changes_nothing():
    # the switch on 28.03.2027 at 02:00: asleep 23:30 (UTC+1) to 07:00 (UTC+2), stored with the end's offset
    c = chart("2027-03-28", "2027-03-27T21:30:00Z", "2027-03-28T05:00:00Z", offset="7200s")
    n = W.normalize(point("2027-03-28", "2027-03-27T21:30:00Z", "2027-03-28T05:00:00Z", offset="7200s"))
    assert (c["start_min"], c["end_min"]) == (n["start_min"], n["end_min"]) and c["end_min"] == 420


def test_a_night_abroad_moves_to_the_gateways_time_or_is_left_out():
    # New York (UTC-5) 23:00-07:00 is 05:00-13:00 in Zurich; awake parts move with it
    c = chart("2026-12-17", "2026-12-17T04:00:00Z", "2026-12-17T12:00:00Z", offset="-18000s",
              stages=[{"startTime": "2026-12-17T08:00:00Z", "endTime": "2026-12-17T08:10:00Z", "type": "AWAKE"}])
    assert (c["date"], c["start_min"], c["end_min"], c["awake"]) == ("2026-12-17", 300, 780, [[540, 550]])
    # New York 00:30-08:30 slept at night (is_night on the local times), but 06:30-14:30 in Zurich ends after 14:00
    assert W.is_night(W.normalize(point("2026-12-17", "2026-12-17T05:30:00Z", "2026-12-17T13:30:00Z",
                                        offset="-18000s")))
    assert chart("2026-12-17", "2026-12-17T05:30:00Z", "2026-12-17T13:30:00Z", offset="-18000s") is None
    # Tokyo (UTC+9) 23:00-07:00 is 15:00-23:00 the day before in Zurich: not drawn either
    assert chart("2026-12-17", "2026-12-16T14:00:00Z", "2026-12-16T22:00:00Z", offset="32400s") is None
    # an evening doze is no night
    assert chart("2026-12-17", "2026-12-16T19:00:00Z", "2026-12-16T21:00:00Z") is None


def test_chart_nights_go_by_the_zurich_date_one_per_date():
    a = W.normalize(point("2026-12-16", "2026-12-15T22:00:00Z", "2026-12-16T06:00:00Z"))
    b = W.normalize(point("2026-12-17", "2026-12-16T22:00:00Z", "2026-12-17T06:00:00Z"))
    nyc = W.normalize(point("2026-12-17", "2026-12-17T04:00:00Z", "2026-12-17T12:00:00Z", offset="-18000s"))
    assert [c["date"] for c in W.chart_nights([a, b], "2026-12-17", "2026-12-17")] == ["2026-12-17"]
    [one] = W.chart_nights([b, nyc])                                   # the same date twice: the longer stays
    assert one["date"] == "2026-12-17" and one["start_min"] == -60


def test_who_may_see_the_nights():
    person = auth.User("p", "single", ["robin"])
    doc = auth.User("d", "multi", ["*"], professional=True)
    parent = auth.User("m", "multi", ["*"])
    share = {"clinicians": True, "parents": False}
    assert W.may_see(person, {}) and W.may_see(doc, share) and not W.may_see(parent, share)
    assert not W.may_see(doc, {"clinicians": False}) and W.may_see(parent, {"parents": True})


def test_nobody_else_sees_the_nights_unless_the_person_ticked_it(tmp_path):
    # review of PR 85: Limited Use wants an explicit yes, so clinicians are no longer ticked by default
    doc = auth.User("d", "multi", ["*"], professional=True)
    w = service(tmp_path, FakeGoogle())
    connect(w, share=None)
    st = w.status("robin")
    assert st["share"] == {"clinicians": False, "parents": False, "assistant": False, "research": False}
    assert not W.may_see(doc, st["share"]) and not W.may_see(doc, {})


# ---- connecting ----

def test_connect_stores_tokens_owner_only_and_records_the_consent(tmp_path):
    g = FakeGoogle()
    w = service(tmp_path, g)
    pid, url = connect(w, share={"clinicians": True, "parents": True})
    q = parse_qs(urlparse(url).query)
    assert q["scope"] == [W.SCOPE_SLEEP] and q["access_type"] == ["offline"] and q["prompt"] == ["consent"]
    assert pid == "robin"
    st = w.status("robin")
    assert st["connected"] and st["share"] == {"clinicians": True, "parents": True, "assistant": False, "research": False}
    assert json.loads(w.tokens_path.read_text())["robin"]["refresh_token"] == "rt-1"
    assert stat.S_IMODE(w.tokens_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(w.dir.stat().st_mode) == 0o700


def test_a_state_works_once_and_only_in_the_browser_that_started(tmp_path):
    w = service(tmp_path, FakeGoogle())
    _, state = w.start("robin", "robin", None, now=NOW)
    with pytest.raises(W.WearableError):
        w.finish(state, "code", "another-browser", now=NOW)
    _, state = w.start("robin", "robin", None, now=NOW)
    w.finish(state, "code", state, now=NOW)
    with pytest.raises(W.WearableError):
        w.finish(state, "code", state, now=NOW)


def test_an_old_state_expires(tmp_path):
    w = service(tmp_path, FakeGoogle())
    _, state = w.start("robin", "robin", None, now=NOW)
    with pytest.raises(W.WearableError, match="too long"):
        w.finish(state, "code", state, now=NOW.replace(hour=9))


def test_denied_access_missing_scope_and_unlinked_account_connect_nothing(tmp_path):
    w = service(tmp_path, FakeGoogle())
    _, state = w.start("robin", "robin", None, now=NOW)
    with pytest.raises(W.WearableError, match="not granted"):
        w.finish(state, None, state, error="access_denied", now=NOW)

    g = FakeGoogle(scope="openid")
    w = service(tmp_path / "b", g)
    with pytest.raises(W.WearableError, match="not ticked"):
        connect(w)
    assert g.revoked and not w.status("robin")["connected"]

    g = FakeGoogle(linked=False)
    w = service(tmp_path / "c", g)
    with pytest.raises(W.WearableError, match="not linked"):
        connect(w)
    assert g.revoked == ["rt-1"] and not w.status("robin")["connected"]


def test_not_offered_without_settings_or_for_personas(tmp_path):
    w = W.Wearables(tmp_path, W.GoogleConfig(client_id="", client_secret="", redirect_uri=""), http=FakeGoogle())
    assert not w.status("x")["available"]
    with pytest.raises(W.WearableError):
        w.start("x", "x", None)
    assert service(tmp_path, FakeGoogle()).status("maria", persona=True)["reason"].startswith("Scripted")


# ---- syncing ----

def test_first_sync_pages_through_and_writes_one_file_per_night(tmp_path):
    pts = [point(f"2026-12-{d:02d}", f"2026-12-{d - 1:02d}T23:00:00Z", f"2026-12-{d:02d}T06:00:00Z", name=f"n{d}")
           for d in (15, 16, 17)]
    g = FakeGoogle(pts)
    w = service(tmp_path, g)
    connect(w)
    r = w.sync("robin", now=NOW)
    assert r == {"written": 3, "nights": 3, "last_night": "2026-12-17"}
    calls = g.data_calls()
    assert len(calls) == 2                                          # two pages
    assert 'civil_end_time >= "2026-09-19"' in parse_qs(urlparse(calls[0][1]).query)["filter"][0]   # 90 days back
    assert [n["date"] for n in w.nights("robin")] == ["2026-12-15", "2026-12-16", "2026-12-17"]
    assert w.status("robin")["last_night"] == "2026-12-17"

    # the next run fetches the last nights again and rewrites only what changed
    g.calls.clear()
    assert w.sync("robin", now=NOW)["written"] == 0
    assert '"2026-12-14"' in parse_qs(urlparse(g.data_calls()[0][1]).query)["filter"][0]
    g.points[2]["sleep"]["summary"]["minutesAsleep"] = "410"        # the stages arrived later
    assert w.sync("robin", now=NOW)["written"] == 1


def test_the_first_sync_runs_right_after_connecting(tmp_path):
    g = FakeGoogle([point("2026-12-17", "2026-12-16T23:00:00Z", "2026-12-17T06:00:00Z")])
    w = service(tmp_path, g, sync_now=True)
    connect(w)
    assert w.status("robin")["nights"] == 1


def test_an_expired_access_token_is_renewed(tmp_path):
    g = FakeGoogle([point("2026-12-17", "2026-12-16T23:00:00Z", "2026-12-17T06:00:00Z")])
    w = service(tmp_path, g)
    connect(w)
    later = NOW.replace(hour=10)
    w.sync("robin", now=later)
    assert any(c[2].get("grant_type") == "refresh_token" for c in g.calls)
    assert json.loads(w.tokens_path.read_text())["robin"]["access_token"] == "at-2"


def test_a_revoked_connection_asks_to_connect_again(tmp_path):
    g = FakeGoogle()
    w = service(tmp_path, g)
    connect(w)
    g.refresh_error = "invalid_grant"
    with pytest.raises(W.ReconnectNeeded):
        w.sync("robin", now=NOW.replace(hour=10))
    st = w.status("robin")
    assert st["status"] == "reconnect" and "connect again" in st["error"]
    assert w.sync_all(now=NOW.replace(hour=11), out=lambda s: None) == 0     # not synced while it needs reconnecting


def test_too_many_requests_back_off_then_wait_for_the_next_run(tmp_path):
    g = FakeGoogle([point("2026-12-17", "2026-12-16T23:00:00Z", "2026-12-17T06:00:00Z")])
    w = service(tmp_path, g)
    connect(w)
    g.api_status = [429, 503]
    assert w.sync("robin", now=NOW)["written"] == 1
    g.api_status = [429] * 10
    with pytest.raises(W.WearableError, match="next run"):
        w.sync("robin", since=date(2026, 12, 1), now=NOW)
    assert w.status("robin")["connected"] and w.status("robin")["error"]


def test_disconnect_revokes_and_deletes_everything(tmp_path):
    g = FakeGoogle([point("2026-12-17", "2026-12-16T23:00:00Z", "2026-12-17T06:00:00Z")])
    w = service(tmp_path, g)
    connect(w)
    w.sync("robin", now=NOW)
    assert w.disconnect("robin")
    assert g.revoked == ["rt-1"]
    assert not w.night_dir("robin").exists() and "robin" not in json.loads(w.tokens_path.read_text())
    assert not w.status("robin")["connected"] and w.sync("robin", now=NOW)["written"] == 0


def forbidden(reason):
    return {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "no",
                      "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}]}}


def test_a_403_of_the_project_waits_for_the_next_run_and_only_the_persons_own_asks_to_reconnect(tmp_path):
    g = FakeGoogle([point("2026-12-17", "2026-12-16T23:00:00Z", "2026-12-17T06:00:00Z")])
    w = service(tmp_path, g)
    connect(w)
    for reason in ("SERVICE_DISABLED", "RATE_LIMIT_EXCEEDED", None):
        g.api_status, g.api_body = [403], (forbidden(reason) if reason else {"error": {"message": "no"}})
        with pytest.raises(W.WearableError, match="next run") as e:
            w.sync("robin", now=NOW)
        assert not isinstance(e.value, W.ReconnectNeeded)
        assert w.status("robin")["status"] == "connected" and "robin" in w.connected()
    assert w.sync("robin", now=NOW)["written"] == 1                  # the next run goes through
    g.api_status, g.api_body = [403], forbidden("ACCESS_TOKEN_SCOPE_INSUFFICIENT")
    with pytest.raises(W.ReconnectNeeded):
        w.sync("robin", now=NOW)
    assert w.status("robin")["status"] == "reconnect"


def test_a_disconnect_while_a_sync_renews_the_token_leaves_no_token_behind(tmp_path):
    g = FakeGoogle([point("2026-12-17", "2026-12-16T23:00:00Z", "2026-12-17T06:00:00Z")])
    w = service(tmp_path, g)
    connect(w)
    g.on_refresh = lambda: (setattr(g, "on_refresh", None), w.disconnect("robin"))
    with pytest.raises(W.WearableError):
        w.sync("robin", now=NOW.replace(hour=10))                    # the access token expired: renewed
    assert "robin" not in json.loads(w.tokens_path.read_text())
    assert not w.night_dir("robin").exists()


def test_disconnect_says_whether_google_confirmed_the_revoke(tmp_path):
    g = FakeGoogle()
    w = service(tmp_path, g)
    connect(w)
    g.revoke_status = 503
    assert w.disconnect("robin") == {"deleted": True, "revoked": False}
    assert "robin" not in json.loads(w.tokens_path.read_text())      # our copy is deleted anyway
    assert w.disconnect("robin") == {"deleted": False, "revoked": None}


def test_the_research_comparison_needs_its_own_tick(tmp_path):
    w = service(tmp_path, FakeGoogle())
    connect(w, share={"clinicians": True})
    assert not w.agreed_to_research("robin") and w.status("robin")["share"]["research"] is False
    w.set_share("robin", {"clinicians": True, "research": True})
    assert w.agreed_to_research("robin")


# ---- API ----

@pytest.fixture
def portal(tmp_path):
    s = make_run(tmp_path)
    home = s.home_dir
    home.mkdir(parents=True, exist_ok=True)
    (home / "profiles.json").write_text(json.dumps({"profiles": [
        {"id": "robin", "name": "Robin", "source": "gw_robin_a"},
        {"id": "maria", "name": "Maria", "source": "gw_test_a", "persona": "gw_test_a"}]}))
    users = auth.UserStore(home)
    users.add("robin", "pw", "single", ["robin"])
    users.add("maria", "pw", "single", ["maria"])
    users.add("doc", "pw", "multi", ["*"], professional=True)
    users.add("mum", "pw", "multi", ["*"])
    g = FakeGoogle([point("2026-12-17", "2026-12-16T23:00:00Z", "2026-12-17T06:00:00Z")])
    w = W.Wearables(home, CFG, http=g, sleep=lambda s: None, background=lambda f: f())
    app = create_app(s, wearables=w)

    def client(name):
        c = TestClient(app)
        assert c.post("/api/login", json={"username": name, "password": "pw"}).status_code == 200
        return c
    return client, w, g


def test_api_only_the_person_connects_and_the_callback_needs_the_browser_cookie(portal):
    client, w, g = portal
    doc = client("doc")
    assert doc.post("/api/profiles/robin/wearables/google/start", json={}).status_code == 403
    assert client("maria").post("/api/profiles/maria/wearables/google/start", json={}).status_code == 409
    me = client("robin")
    assert me.post("/api/profiles/robin/wearables/whoop/start", json={}).status_code == 404     # not supported yet
    st = me.get("/api/profiles/robin/wearables").json()          # the choice in My week (Wearables in general)
    assert st["devices"] == [{"id": "google", "name": "Fitbit", "via": "Google Health", "available": True, "reason": ""}]
    assert st["device"] is None and "WHOOP" in st["other_wearables"]
    r = me.post("/api/profiles/robin/wearables/google/start", json={"clinicians": True, "parents": False})
    assert r.status_code == 200
    state = parse_qs(urlparse(r.json()["url"]).query)["state"][0]
    assert "lax" in r.headers["set-cookie"].lower() and W.CALLBACK_PATH in r.headers["set-cookie"]

    stranger = TestClient(me.app)                                # another browser, same link
    bad = stranger.get(W.CALLBACK_PATH, params={"state": state, "code": "c"}, follow_redirects=False)
    assert bad.status_code == 303 and "wearables=error" in bad.headers["location"]

    r = me.post("/api/profiles/robin/wearables/google/start", json={})
    state = parse_qs(urlparse(r.json()["url"]).query)["state"][0]
    ok = me.get(W.CALLBACK_PATH, params={"state": state, "code": "c"}, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/?wearables=connected"
    st = me.get("/api/profiles/robin/wearables").json()
    assert st["connected"] and st["nights"] == 1 and st["device"] == "Fitbit"


def test_api_nights_only_for_whom_the_person_allowed(portal):
    client, w, g = portal
    connect(w, share={"clinicians": True, "parents": False})
    me, doc, mum = client("robin"), client("doc"), client("mum")
    out = me.get("/api/profiles/robin/wearables/nights").json()
    assert out["device"] == "Fitbit"
    [night] = out["nights"]
    assert night["date"] == "2026-12-17" and "stages" not in night and "device" not in night   # the short form
    assert me.get("/api/profiles/robin/wearables/nights?first=2026-12-17&last=2026-12-17").json()["nights"]
    assert not me.get("/api/profiles/robin/wearables/nights?first=2026-12-18").json()["nights"]
    assert me.get("/api/profiles/robin/wearables/nights?first=17.12.").status_code == 400
    assert doc.get("/api/profiles/robin/wearables/nights").status_code == 200
    assert mum.get("/api/profiles/robin/wearables/nights").status_code == 403
    for st in (mum.get("/api/wearables").json()["profiles"]["robin"],
               mum.get("/api/profiles/robin/wearables").json()):
        assert st["connected"] and not {"share", "last_night", "nights", "error", "connected_at"} & set(st)
        assert st["device"] == "Fitbit"                                # which wearable, for everybody who sees the person
    st = doc.get("/api/profiles/robin/wearables").json()             # allowed: the details, not the choices
    assert st["last_night"] == "2026-12-17" and "share" not in st
    assert me.put("/api/profiles/robin/wearables/share", json={"clinicians": False}).json()["share"]["clinicians"] is False
    assert doc.get("/api/profiles/robin/wearables/nights").status_code == 403
    assert doc.put("/api/profiles/robin/wearables/share", json={"clinicians": True}).status_code == 403
    assert doc.delete("/api/profiles/robin/wearables").status_code == 403
    assert "last_night" not in doc.get("/api/profiles/robin/wearables").json()     # no longer allowed
    out = me.delete("/api/profiles/robin/wearables").json()
    assert out["connected"] is False and out["revoked"] is True and out["google_connections_url"]
    assert g.revoked == ["rt-1"]


def test_api_deleting_the_profile_deletes_the_wearable_data(portal):
    client, w, g = portal
    connect(w)
    g.revoke_status = 500
    out = client("doc").delete("/api/profiles/robin").json()
    assert out["ok"] and out["wearable_revoked"] is False
    assert not w.status("robin")["connected"] and not w.night_dir("robin").exists()


def test_the_login_code_stays_out_of_the_access_log():
    import logging
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                            ("1.2.3.4:0", "GET", W.CALLBACK_PATH + "?state=s&code=secret-code", "1.1", 303), None)
    W.HideCallbackQuery().filter(rec)
    assert "secret-code" not in rec.getMessage() and W.CALLBACK_PATH in rec.getMessage()
    other = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                              ("1.2.3.4:0", "GET", "/api/me?x=1", "1.1", 200), None)
    W.HideCallbackQuery().filter(other)
    assert "/api/me?x=1" in other.getMessage()
