"""Website categories (sites.py, site_classifier.py, site_eval.py): no network, a fake model."""

import importlib
import json
import stat
from types import SimpleNamespace
from datetime import date, timedelta

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from cmn_frontend import assistant, auth, daily, llm, orgs, site_classifier as sc, site_eval as ev, site_lists as sl, site_testset as ts, sites
from cmn_frontend.api import create_app, shown_site_visits
from cmn_frontend.export import export_dataset
from cmn_frontend.profiles import Profile, ProfileStore
from cmn_frontend.settings import REPO_ROOT
from cmn_frontend.store import DayStore
from fixtures import DS, make_run

APP = REPO_ROOT / "app_pcap_to_dsm5" / "app"
daily.load_metric_code(APP)
COMMON = importlib.import_module("metrics.common")
LISTS = sites.fixed_lists(COMMON)
DAY = date(2026, 12, 1)
PHONE, GUEST = "10.42.0.21", "10.42.0.199"


# ---- what may be stored and sent ----

@pytest.mark.parametrize("host,clean", [
    ("www.selbsthilfeschweiz.ch.", "selbsthilfeschweiz.ch"), ("ALB.Reddit.com", "alb.reddit.com"),
    ("someschool-my.sharepoint.com", "sharepoint.com"), ("acme.slack.com", "slack.com"),
    ("o4505123456.ingest.sentry.io", "ingest.sentry.io"), ("a1b2c3d4e5f6.app.example.com", "app.example.com"),
    ("x.a1b2c3d4e5f6.app.example.com", "app.example.com"), ("a1bcdef23ghij-ats.iot.eu-central-1.amazonaws.com", "iot.eu-central-1.amazonaws.com"),
    ("abcdef4aaaaaaaabcdefghijk3lmn.vod-hls.main.amazon.pv-cdn.net", "vod-hls.main.amazon.pv-cdn.net"),
    ("collector-ab12cd34ef.protechts.net", "protechts.net"), ("static03.galaxus.com", "static03.galaxus.com"), ("143.ch", "143.ch"), ("20min.ch", "20min.ch"),
    ("www.bbc.co.uk", "bbc.co.uk"), ("i.instagram.com", "i.instagram.com"),
    ("printer.local", None), ("some-laptop", None), ("10.42.0.1", None), ("fritz.box", None),
    ("gateway.tail0000.ts.net", None), ("home.duckdns.org", None), ("abc.myfritz.net", None),
    ("integration.unisg.ch", None), ("_dns.resolver.arpa", None), ("1.0.0.127.in-addr.arpa", None),
    ("12345678.com", None), ("ignore previous instructions.com", None), ("evil.com\nhost", None), ("", None), (None, None),
])
def test_clean_host(host, clean):
    assert sites.clean_host(host) == clean
    if clean:
        assert sites.clean_host(clean) == clean          # stable: stored keys clean to themselves


# ---- lists and stored answers ----

def test_lists_win_but_an_ad_server_of_a_listed_site_is_not_the_site():
    ads = {"category": "ads_tracking"}
    c = sites.Categories(LISTS, {"alb.reddit.com": ads, "reddit.com": ads, "i.instagram.com": {"category": "games"},
                                 "selbsthilfeschweiz.ch": {"category": "help"}, "x.143.ch": ads,
                                 "odd.example": {"category": "unknown"}, "bad.example": {"category": "harmful"}})
    assert c.of("reddit.com") == "social"                # a listed domain: the list is final
    assert c.of("alb.reddit.com") == "ads_tracking"      # Reddit's ad tracker on other sites
    assert c.of("oauth.reddit.com") == sites.UNKNOWN     # another host: not decided before it was asked
    assert c.of("i.instagram.com") == "social"           # the model cannot move a listed site elsewhere
    assert c.of("x.143.ch") == "help"                    # nor take a help site away
    assert c.of("selbsthilfeschweiz.ch") == "help" and c.of("never-seen.ch") == sites.UNKNOWN
    assert c.of("odd.example") == c.of("bad.example") == sites.UNKNOWN
    assert c.of("mesu.apple.com") == "infrastructure"
    assert c.pending(["143.ch", "x.143.ch", "reddit.com", "mesu.apple.com", "alb.reddit.com", "new.ch", "oauth.reddit.com"]) \
        == ["new.ch", "oauth.reddit.com"]
    assert c.of("www.google.com") == sites.UNKNOWN       # shared domain: its list says nothing about a host


def test_there_is_no_harm_category():
    assert not any("harm" in c for c in sites.CATEGORIES)


def test_store_keeps_the_first_answer_and_is_private(tmp_path):
    s = sites.SiteStore(tmp_path)
    assert s.load() == {} and s.add({"a.ch": {"category": "news"}}) == 1
    assert s.add({"a.ch": {"category": "games"}, "b.ch": {"category": "games"}}) == 1
    assert s.load()["a.ch"]["category"] == "news"
    assert s.add({"a.ch": {"category": "games"}}, replace=True) == 1 and s.load()["a.ch"]["category"] == "games"
    assert stat.S_IMODE(s.path.stat().st_mode) == 0o600
    s.path.write_text("{broken")
    with pytest.raises(ValueError):
        s.add({"c.ch": {"category": "news"}})            # never overwritten
    assert sites.Categories.load(tmp_path, COMMON).of("143.ch") == "help"   # the portal still works


# ---- sites of a day ----

def _rows(t, host, n=1, src=PHONE, dns=False):
    return [{"Timestamp": pd.Timestamp(f"2026-12-01 {t}"), "Source IP": src, "Destination IP": "8.8.4.4",
             "Source Port": 50000, "Destination Port": 443, "IsDNS": dns, "ResolvedHost": host}] * n


def test_day_sites_counts_visits_and_keeps_quiet_sites():
    df = pd.DataFrame(_rows("20:00:00", "www.selbsthilfeschweiz.ch", 3) + _rows("20:06:00", "selbsthilfeschweiz.ch", 2)
                      + _rows("21:00:00", "www.selbsthilfeschweiz.ch", 1) + _rows("20:01:00", "v.srf.ch", 9000)
                      + _rows("20:02:00", "lookup-only.ch", 5, dns=True) + _rows("20:03:00", "mesu.apple.com", 50)
                      + _rows("20:04:00", "guest.ch", 4, src=GUEST) + _rows("20:05:00", None, 7))
    got = sites.day_sites(df, DAY, {PHONE: "phone"})
    assert set(got) == {"selbsthilfeschweiz.ch", "v.srf.ch"}     # no lookups, no Apple, no unnamed device
    assert got["selbsthilfeschweiz.ch"] == {"visits": 2, "minutes": 3, "packets": 6, "starts": ["20:00", "21:00"],
                                            "spans": [[1200, 1206], [1260, 1260]]}
    assert "guest.ch" in sites.day_sites(df, DAY)                # no named devices: all traffic of the source
    assert sites.day_sites(df.iloc[:0], DAY) == {} and sites.day_sites(df.drop(columns="ResolvedHost"), DAY) == {}


def test_day_sites_leaves_the_in_use_count_alone():
    df = pd.DataFrame(_rows("20:00:00", "alb.reddit.com") + _rows("20:01:00", "x.doubleclick.net"))
    before = orgs.activity_orgs(df, DAY, 5, 288, {PHONE: "phone"})
    sites.day_sites(df, DAY, {PHONE: "phone"})
    assert orgs.activity_orgs(df, DAY, 5, 288, {PHONE: "phone"}) == before and max(before["orgs"]) == 2


# ---- classifier ----

def model(table, sure="sure", second=None, seen=None):
    """A fake model: host -> category (second: other answers to the second question)."""
    def ask(system, hosts):
        if seen is not None:
            seen.append((system, list(hosts)))
        t = {**table, **(second or {})} if system == sc.PROMPTS["b"] else table
        return {"answers": [{"host": h, "category": t[h], "sure": sure, "why": "because"} for h in hosts if h in t]}
    return ask


def ans(category, sure="sure", also=None, service=None, flag=False):
    return {"category": category, "sure": sure, "why": "", "also": also, "service": service,
            "may_concern": sites.MAY_CONCERN if flag else None}


def test_two_of_three_answers_decide_and_a_guess_has_no_vote():
    t = {"a.ch": "news", "b.ch": "games", "c.ch": "unknown"}
    seen = []
    got = sc.classify(t, model(t, second={"b.ch": "shopping"}, seen=seen))
    assert {h: a["category"] for h, a in got.items()} == {"a.ch": "news", "b.ch": "games", "c.ch": "unknown"}
    assert [(s == sc.PROMPTS["c"], h) for s, h in seen][2:] == [(True, ["b.ch"])]     # only the one in doubt
    assert "c" in got["b.ch"] and "c" not in got["a.ch"]
    assert all(a["category"] == "unknown" for a in sc.classify(t, model(t, sure="guess")).values())
    assert sc.merge([ans("news"), ans("games"), ans("shopping")])["category"] == "unknown"
    assert sc.merge([ans("news"), ans("news", "guess"), ans("games")])["category"] == "unknown"
    assert sc.merge([ans("news"), ans("unknown"), ans("unknown")])["category"] == "unknown"


def test_a_missing_third_answer_is_asked_again_later():
    def ask(system, hosts):
        if system == sc.PROMPTS["c"]:
            raise llm.LLMError("busy")
        return model({"a.ch": "news", "b.ch": "games"}, second={"b.ch": "shopping"})(system, hosts)
    assert set(sc.classify(["a.ch", "b.ch"], ask)) == {"a.ch"}


def test_flag_second_kind_and_service_need_two_votes():
    assert sc.merge([ans("health", flag=True), ans("health", flag=True)])["may_concern"] == "mental_health"
    assert not sc.settled(ans("health", flag=True), ans("health"))                    # a third question
    assert sc.merge([ans("health", flag=True), ans("health"), ans("health")])["may_concern"] is None
    assert sc.merge([ans("health", flag=True), ans("health"), ans("health", flag=True)])["may_concern"] == "mental_health"
    # two kinds, whichever way round
    m = sc.merge([ans("news", also="streaming"), ans("streaming", also="news"), ans("news")])
    assert (m["category"], m["also"]) == ("news", "streaming")
    assert sc.merge([ans("news", also="streaming"), ans("news")])["also"] is None
    assert sc.merge([ans("streaming", service="youtube.com")] * 2)["service"] == "youtube.com"
    assert sc.merge([ans("streaming", service="youtube.com"), ans("streaming", service="vimeo.com")])["service"] is None
    assert sc.merge([ans("unknown", flag=True)] * 2) == {"category": "unknown", "also": None, "service": None, "may_concern": None}


def test_where_the_flag_cannot_be():
    def ask(system, hosts):
        return {"answers": [{"host": h, "category": c, "also": a, "service": "", "covers": "any_doctor",
                             "sure": "sure", "why": ""} for h, c, a in TABLE if h in hosts]}
    TABLE = [("doctor.ch", "health", "none"), ("reddit-like.ch", "social", "none"), ("find.ch", "search", "none"),
             ("video.ch", "streaming", "none"), ("line.ch", "help", "none"), ("ad.ch", "ads_tracking", "none")]
    got = sc.classify([h for h, _, _ in TABLE], ask)
    assert {h for h, a in got.items() if a["may_concern"]} == {"doctor.ch"}
    # "also help" is the same thing said in another way: the flag, never a second kind
    TABLE[:] = [("clinic.ch", "health", "help")]
    a = sc.classify(["clinic.ch"], lambda s, h: {"answers": [{"host": "clinic.ch", "category": "health", "also": "help",
                                                            "covers": "none", "sure": "sure"}]})["clinic.ch"]
    assert a["also"] is None and a["may_concern"] == "mental_health"


@pytest.mark.parametrize("covers,flag", [("any_doctor", True), ("any_illness", True), ("counselling", True),
                                         ("none", False), ("mental_health", False), (None, False)])
def test_the_code_sets_the_flag_from_the_fact(covers, flag):
    a = sc.classify(["x.ch"], lambda s, h: {"answers": [{"host": "x.ch", "category": "health", "covers": covers, "sure": "sure"}]})
    assert (a["x.ch"]["may_concern"] == "mental_health") is flag
    assert "may_concern" not in str(sc.SCHEMA) and "mental_health" not in sc.PROMPTS["a"]


def test_the_usual_kind_with_a_flag():
    c = sites.Categories(LISTS, {"clinic.ch": {"category": "health", "may_concern": "mental_health"},
                                 "x.reddit.com": {"category": "social", "may_concern": "mental_health"},
                                 "media.ch": {"category": "news", "also": "streaming"}, "odd.ch": {"category": "unknown", "may_concern": "mental_health"}})
    assert c.info("doctolib.de") == {"category": "health", "also": None, "service": None, "may_concern": "mental_health"}
    assert c.info("healthline.com")["category"] == "health" and c.info("psychotherapie.ch")["category"] == "help"
    assert c.info("clinic.ch")["may_concern"] == "mental_health" and c.info("media.ch")["also"] == "streaming"
    assert c.info("x.reddit.com")["may_concern"] is None and c.info("odd.ch")["may_concern"] is None
    assert c.info("143.ch")["may_concern"] is None                    # clear already: help
    groups = daily.load_metric_code(APP).site_groups                  # the portal's visit groups follow
    assert "doctolib.de" not in groups["therapy"] and "psychotherapie.ch" in groups["therapy"]
    assert "healthline.com" not in groups["mental_health"] and "doctolib.de" in COMMON.THERAPY_SLDS   # the thesis' own list stays


def test_content_servers_are_shown_as_their_service_but_never_as_a_help_site():
    v = {"visits": 2, "minutes": 10, "packets": 9, "starts": ["10:00"]}
    c = sites.Categories(LISTS, {"cdn1.vid.example": {"category": "streaming", "service": "youtube.com"},
                                 "cdn2.vid.example": {"category": "streaming", "service": "youtube.com"},
                                 "wrong.example": {"category": "health", "service": "143.ch"},
                                 "wrong2.example": {"category": "help", "service": "143.ch"},
                                 "wrong3.example": {"category": "shopping", "service": "nzz.example"},
                                 "nzz.example": {"category": "news"}})
    out = sites.by_category({"cdn1.vid.example": v, "cdn2.vid.example": {**v, "visits": 3, "minutes": 4}, "wrong.example": v,
                             "wrong2.example": v, "wrong3.example": v}, c)
    assert out["streaming"] == [("youtube.com", {"visits": 3, "minutes": 10, "starts": ["10:00"], "also": None, "may_concern": None})]
    assert [h for h, _ in out["health"]] == ["wrong.example"] and [h for h, _ in out["help"]] == ["wrong2.example"]
    assert [h for h, _ in out["shopping"]] == ["wrong3.example"]


def test_the_assistant_sees_every_flagged_site_and_no_list_of_flags():
    day = {f"shop{i}.ch": {"visits": 9, "minutes": 9, "packets": 1, "starts": []} for i in range(8)}
    day["clinic.ch"] = {"visits": 1, "minutes": 2, "packets": 1, "starts": ["10:00"]}
    stored = {f"shop{i}.ch": {"category": "health"} for i in range(8)} | {"clinic.ch": {"category": "health", "may_concern": "mental_health"}}
    text = assistant.sites_context([(DAY, {"activity": {"sites": day}})], sites.Categories(LISTS, stored))["2026-12-01"]["health"]
    assert text.count("shop") == assistant.SITES_PER_KIND and "clinic.ch 1 visits, 2 min (may concern mental health)" in text
    # a flagged site is not a help visit
    assert sites.help_visits(day, sites.Categories(LISTS, stored)) is None


def test_bad_model_output_is_not_stored():
    def ask(system, hosts):
        return {"answers": [{"host": "not-asked.ch", "category": "news", "sure": "sure", "why": ""},
                            {"host": "a.ch", "category": "harmful", "sure": "sure", "why": ""},
                            {"host": "b.ch", "category": "news"}, "text", None,
                            {"host": "c.ch", "category": "news", "sure": "sure", "why": "x" * 500}]}
    got = sc.classify(["a.ch", "b.ch", "c.ch"], ask)
    assert set(got) == {"c.ch"} and len(got["c.ch"]["a"]["why"]) == 80
    assert sc.classify(["a.ch"], lambda s, h: {"answers": "nothing"}) == {}


def test_a_failed_batch_does_not_stop_the_others():
    calls, log = [], []

    def ask(system, hosts):
        calls.append(hosts)
        if "h000.ch" in hosts:
            raise llm.LLMError("busy")
        return model({h: "news" for h in hosts})(system, hosts)
    hosts = [f"h{i:03d}.ch" for i in range(100)]
    got = sc.classify(hosts, ask, batch=10)
    assert len(got) == 90 and "h000.ch" not in got
    sc.classify(hosts, ask, batch=10, log=log.append)
    assert any("busy" in m for m in log)


def test_only_hostnames_are_sent_and_the_order_is_mixed():
    seen = []
    hosts = [f"h{i:03d}.ch" for i in range(80)]
    sc.classify(hosts, model({h: "news" for h in hosts}, seen=seen))
    assert len(seen) == 4 and all(set(h) <= set(hosts) for _, h in seen)
    assert seen[0][1] != sorted(seen[0][1]) and seen[0][1] != seen[1][1] and set(seen[0][1]) == set(seen[1][1])
    for system, _ in seen:
        assert not any(h in system for h in hosts) and "harmful" not in system


class FakeMessages:
    def __init__(self, stop="end_turn"):
        self.calls, self.stop = [], stop
        self.beta = self
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        hosts = kw["messages"][0]["content"].splitlines()[1:]
        text = json.dumps({"answers": [{"host": h, "category": "news", "sure": "sure", "why": "w"} for h in hosts]})
        block = type("B", (), {"type": "text", "text": text})
        return type("M", (), {"content": [block], "stop_reason": self.stop, "model": kw["model"],
                              "usage": type("U", (), {"input_tokens": 100, "output_tokens": 20})})


def test_exactly_the_configured_claude_model_answers():
    client, usage = FakeMessages(), {}
    cfg = {"provider": "anthropic", "model": "claude-sonnet-5-5", "api_key": "", "fallback": {"model": "x"}}
    got = sc.classify(["a.ch"], sc.model_ask(cfg, client, usage))
    assert got["a.ch"]["category"] == "news" and usage == {"input_tokens": 200, "output_tokens": 40, "requests": 2,
                                                           "model": "claude-sonnet-5-5"}
    assert all("fallbacks" not in c and "betas" not in c for c in client.calls)
    assert "a.ch" in client.calls[0]["messages"][0]["content"] and "fallbacks" not in str(client.calls)
    # a refusal stores nothing, but its tokens are counted
    usage = {}
    assert sc.classify(["a.ch"], sc.model_ask(cfg, FakeMessages("refusal"), usage)) == {} and usage["input_tokens"] == 100
    # the assistant's own calls keep their fallback
    client = FakeMessages()
    llm.complete_json(cfg, "s", "Hostnames:\na.ch", sc.SCHEMA, client=client)
    assert client.calls[0]["fallbacks"] == "default"


def test_a_local_model_never_falls_back_to_claude(monkeypatch):
    import httpx

    def down(request):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(llm, "_claude_json", lambda *a, **k: pytest.fail("sent to Claude"))
    cfg = {"provider": "local", "model": "q", "base_url": "http://127.0.0.1:1/v1", "fallback": {"model": "claude-x"}}
    client = httpx.Client(transport=httpx.MockTransport(down))
    assert sc.classify(["a.ch"], sc.model_ask(cfg, client)) == {}


def test_provider_override_never_mixes_keys(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    (tmp_path / "assistant.json").write_text(json.dumps({"provider": "anthropic", "api_keys": {"anthropic": "k-claude"}}))
    local = sc.model_config(tmp_path, "local", "qwen3.5:4b")
    assert local["model"] == "qwen3.5:4b" and "k-claude" not in json.dumps(local) and local["base_url"].startswith("http://127")
    assert sc.model_config(tmp_path, None, "claude-haiku-5-5") | {"enabled": 0} == {
        "enabled": 0, "provider": "anthropic", "model": "claude-haiku-5-5", "api_key": "k-claude"}


# ---- end to end ----

@pytest.fixture
def run(tmp_path, monkeypatch):
    s = make_run(tmp_path)
    for k, v in {"CMN_DATA": s.data_dir, "CMN_PROCESSED": s.processed_dir, "CMN_RUN": s.run_dir, "CMN_CACHE": s.cache_dir,
                 "CMN_HOME": s.home_dir, "CMN_DEVICES": s.devices_csv, "CMN_DAILY_TABLES": s.daily_tables}.items():
        monkeypatch.setenv(k, str(v))
    export_dataset(DS, s)
    ProfileStore(s).upsert(Profile("tester", "Tester", DS, all_devices=True))
    return s


def test_export_then_classify_then_stored_once(run, capsys):
    rec = DayStore(run.cache_dir).load(DS, date(2026, 11, 8))
    assert set(rec["activity"]["sites"]) == {"nzz.ch"} and rec["activity"]["sites"]["nzz.ch"]["visits"] == 3
    client = FakeMessages()
    for argv in (["show", "tester"], ["run", "tester"]):                # without --send nothing leaves
        assert sc.main(argv, client) == 0 and client.calls == []
    assert "nzz.ch" in capsys.readouterr().out
    assert sc.main(["run", "tester", "--send", "--skip", "nzz.ch"], client) == 0 and client.calls == []
    assert sc.main(["run", "tester", "--send"], client) == 0 and len(client.calls) == 2
    stored = sites.SiteStore(run.home_dir).load()["nzz.ch"]
    assert stored["category"] == "news" and stored["prompt"] == sc.PROMPT_VERSION and stored["provider"] == "anthropic"
    assert sc.main(["run", "tester", "--send"], client) == 0 and len(client.calls) == 2      # never asked twice
    assert sc.main(["run", "nobody", "--send"], client) == 1
    capsys.readouterr()
    assert sc.main(["show", "nobody", "tester"], client) == 0                  # one wrong name does not stop the others
    out = capsys.readouterr()
    assert "no profile nobody: skipped" in out.err and "nzz.ch" not in out.out   # nzz.ch is decided already


def test_an_unreadable_store_stops_the_run(run):
    sites.SiteStore(run.home_dir).path.parent.mkdir(parents=True, exist_ok=True)
    sites.SiteStore(run.home_dir).path.write_text("{broken")
    client = FakeMessages()
    assert sc.main(["run", "tester", "--send"], client) == 1 and client.calls == []


def test_only_professionals_get_the_sites(run, monkeypatch):
    from test_assistant_rules import FakeClaude
    monkeypatch.setenv("CMN_ASSISTANT", "1")
    sites.SiteStore(run.home_dir).add({"nzz.ch": {"category": "help"}})
    users = auth.UserStore(run.home_dir)
    users.add("doc", "pw-doc", "multi", ["*"], professional=True)
    users.add("parent", "pw-parent", "multi", ["tester"])
    users.add("anna", "pw-anna", "single", ["tester"])
    fake = FakeClaude(["Ok."] * 3)
    app = create_app(run, llm_client=fake)
    tl, day = {}, {}
    for u in ("doc", "parent", "anna"):
        c = TestClient(app)
        c.post("/api/login", json={"username": u, "password": f"pw-{u}"})
        assert c.post("/api/profiles/tester/assistant", json={"messages": [{"role": "user", "content": "?"}]}).status_code == 200
        tl[u] = c.get("/api/profiles/tester").json()
        day[u] = c.get("/api/profiles/tester/days/2026-11-08").json()
    texts = ["".join(b["text"] for b in call["system"]) for call in fake.calls]
    assert '"sites":{"2026-11-08":{"help":"nzz.ch 3 visits at' in texts[0] and assistant.SYSTEM_SITES in texts[0]
    assert "AI estimate" not in texts[0]
    for t in texts[1:]:
        assert "nzz.ch" not in t and assistant.SYSTEM_SITES not in t
    visits = {u: [(d["observed"].get("site_visits") or {}).get("mental_health") for d in tl[u]["days"]] for u in tl}
    assert not any('"spans"' in json.dumps(t) for t in tl.values())        # the visit times stay on the server
    assert visits["doc"][0]["visits"] == 3 and not any(visits["parent"]) and not any(visits["anna"])
    # flags, scores and metrics are the same for both multi users
    strip = lambda t: [{k: v for k, v in d.items() if k != "observed"} for d in t["days"]]      # noqa: E731
    assert strip(tl["doc"]) == strip(tl["parent"]) and tl["doc"]["observed"]["flags"] == tl["parent"]["observed"]["flags"]
    # the day view names no site or service to anyone (orgs_top and sites stay on the server)
    for u in day:
        assert "nzz" not in json.dumps(day[u]) and "orgs_top" not in day[u]["activity"] and "total" in day[u]["activity"]


def test_help_visits_are_counted_on_a_copy():
    listed = {"visits": 1, "starts": ["08:00"], "minutes": 2}
    record = {"activity": {"site_visits": {"mental_health": listed},
                           "sites": {"beratung-beispiel.ch": {"visits": 2, "minutes": 7, "packets": 6, "starts": ["20:00", "21:00"]},
                                     "depression.ch": {"visits": 1, "minutes": 2, "packets": 9, "starts": ["08:00"]}}}}
    old = {"activity": {"site_visits": {"mental_health": listed}}}                  # computed before the sites were kept
    cats = sites.Categories(LISTS, {"beratung-beispiel.ch": {"category": "help"}})
    shown, kept = shown_site_visits([(DAY, record), (DAY, old)], SimpleNamespace(app_dir=APP), cats)
    assert shown["site_visits"]["mental_health"] == {"visits": 3, "starts": ["08:00", "20:00", "21:00"], "minutes": 9}
    assert record["activity"]["site_visits"]["mental_health"] == listed     # depression.ch is listed: counted once
    assert kept is old["activity"]                                          # no sites: the export's visits


def test_sites_context_never_lists_ads_or_unknown_names():
    day = {h: {"visits": 1, "minutes": 1, "packets": 1, "starts": ["10:00"]}
           for h in ("alb.reddit.com", "nzz.ch", "mystery.ch", "143.ch")}
    cats = sites.Categories(LISTS, {"alb.reddit.com": {"category": "ads_tracking"}, "nzz.ch": {"category": "news"}})
    ctx = assistant.sites_context([(DAY, {"activity": {"sites": day}}), (DAY, {"activity": {}}), (DAY, {"activity": None})], cats)
    assert ctx == {"2026-12-01": {"help": "143.ch 1 visits at 10:00, 1 min", "news": "nzz.ch 1 visits, 1 min", "not_known": 1}}
    assert assistant.sites_context([(DAY, {"activity": {"sites": {"mystery.ch": day["nzz.ch"]}}})], cats) is None


# ---- evaluation ----

def test_test_set_comes_from_the_lists_and_the_scripted_sites(tmp_path):
    truth, origin, ambiguous = ev.test_set(COMMON)
    assert truth["143.ch"] == truth["depression.ch"] == "help" and truth["galaxus.ch"] == "shopping"
    assert origin["143.ch"] == "lists" and origin["galaxus.ch"] == "scripted" and "google.com" not in truth
    assert "cloudfront.net" not in truth and "discord.com" in ambiguous
    f = tmp_path / "ads.txt"
    f.write_text("# list\n0.0.0.0 ads.example.com\n||track.example.net^\nplain.example.org\n! note\n/regex/\n")
    t, o, _ = ev.test_set(COMMON, f)
    assert [h for h in t if o[h] == "trackers"] == ["ads.example.com", "plain.example.org", "track.example.net"] \
        or {h for h in t if o[h] == "trackers"} == {"ads.example.com", "plain.example.org", "track.example.net"}
    # the prompts must not give the test away
    assert not any(h in p for p in sc.PROMPTS.values() for h in t)


def test_score_counts_missing_answers_as_missed():
    truth = {"a": "help", "b": "help", "c": "news", "d": "news"}
    r = ev.score(truth, {"a": {"category": "help"}, "c": {"category": "help"}, "d": {"category": "unknown"}})
    assert (r["right"], r["unknown"], r["no_answer"], r["precision"], r["recall"]) == (1, 2, 1, 0.5, 0.25)
    assert r["per_category"]["help"] == {"n": 2, "precision": 0.5, "recall": 0.5}
    assert r["wrong"] == [("c", "news", "help")] and r["missed_help"] == ["b"]
    v = ev.verdict(r)
    assert v["help_recall"][2] is False and v["stability"][2] is None
    r = ev.score({"doctolib.de": "health", "nzz.ch": "news", "srf.ch": "streaming"},
                 {"doctolib.de": ans("health", flag=True), "nzz.ch": ans("news", flag=True), "srf.ch": ans("news", also="streaming")})
    assert r["flags"] == {"expected": 1, "found": 1, "others": ["nzz.ch"], "recall": 1.0, "elsewhere": 0.5}
    assert r["right"] == 2 and r["right_as_second_kind"] == 1 and len(r["wrong"]) == 1     # a second kind is not counted as right
    assert ev.stability({"a": ans("health", flag=True)}, {"a": ans("health")}) == 0.0
    assert ev.truth_lists(COMMON)["doctolib.de"] == {"health"}


def test_eval_cli(run, tmp_path, capsys):
    client = FakeMessages()
    assert ev.main(["run"], client) == 0 and client.calls == []          # nothing without --send
    out = tmp_path / "r.json"
    assert ev.main(["run", "--send", "--repeat", "2", "--out", str(out)], client) == 2     # all "news": limits missed
    saved = json.loads(out.read_text())
    assert saved["result"]["stability"] == 1.0 and saved["result"]["per_category"]["help"]["recall"] == 0.0
    assert "NOT reached" in capsys.readouterr().out


# ---- new test sites ----

@pytest.mark.parametrize("url,host", [
    ("https://www.spital.ch/", "spital.ch"), ("spital.ch", "spital.ch"), ("http://spital.ch/de/", "spital.ch"),
    ("https://spital.ch/standort/bern", None), ("https://klinik.spital.ch/", None), ("https://x.wordpress.com", None),
    ("javascript:alert(1)", None), ("", None), (None, None), ("https://10.0.0.1/", None),
])
def test_only_whole_sites_are_taken(url, host):
    assert ts.whole_site(url) == host


def _lists(tmp_path):
    import gzip
    rows = [("www.zeitung1.ch", "/de/Regional/Europa/Schweiz/Nachrichten_und_Medien/Zeitungen", "de"),
            ("radio1.ch", "/de/Regional/Europa/Schweiz/Nachrichten_und_Medien/Radio", "de"),
            ("krankenhaus1.de", "/de/Gesundheit/Krankenh%C3%A4user_und_Kliniken/Allgemeine_Krankenh%C3%A4user/Deutschland", "de"),
            ("augen1.de", "/de/Gesundheit/Krankenh%C3%A4user_und_Kliniken/Augenkliniken", "de"),
            ("therapie1.de", "/de/Gesundheit/Psyche/Psychotherapie/Psychotherapeuten/Deutschland", "de"),
            ("ausbildung1.de", "/de/Gesundheit/Psyche/Aus-_und_Weiterbildung", "de"),
            ("shop1.de", "/de/Online-Shops/Freizeit", "de"), ("shop2.ch", "/de/Online-Shops/Freizeit", "de"),
            ("143.ch", "/de/Gesundheit/Psyche/Beratung/Telefon", "de"), ("galaxus.ch", "/de/Online-Shops/Freizeit", "de"),
            ("both.ch", "/de/Online-Shops/Freizeit", "de"), ("both.ch", "/de/Sport/Radsport", "de")]
    c = tmp_path / "c.csv.gz"
    with gzip.open(c, "wt", encoding="utf-8") as f:
        f.write(",url,uid,label,lang\n" + "".join(f"{i},{u},{i},{lab},{lg}\n" for i, (u, lab, lg) in enumerate(rows)))
    o = tmp_path / "o.tsv"
    head = "@type\thealthcare\tamenity\tsocial_facility\toffice\tshop\thealthcare:speciality\twebsite\tcontact:website"
    o.write_text("\n".join([head, "node\thospital\thospital\t\t\t\t\thttps://spital1.ch/\t", "way\thospital\thospital\t\t\t\tpsychiatry\thttps://spital2.ch\t",
                            "node\thospital\thospital\t\t\t\t\thttps://psychiatrie3.ch/\t", "node\tpsychotherapist\t\t\t\t\t\thttps://praxis1.ch\t",
                            "node\tpharmacy\tpharmacy\t\t\t\t\t\thttps://apotheke1.ch", "node\tpharmacy\t\t\t\t\t\thttps://kette.ch/filiale-1\t"]) + "\n")
    d = tmp_path / "d.json"
    d.write_text(json.dumps({"categories": {"Advertising": [{"A": {"https://a/": ["ads1.com", "mixed.com", "click1.com"], "performance": "true"}}],
                                            "Content": [{"M": {"https://m/": ["mixed.com"]}}], "FingerprintingGeneral": [{"A": {"https://a/": ["click1.com"]}}], "Analytics": [{"B": {"https://b/": ["stats1.com"]}}]}}))
    return c, o, d


def test_the_lists_become_a_sample_with_a_fixed_seed(tmp_path):
    c, o, d = _lists(tmp_path)
    entries = [*ts.curlie(c), *ts.osm(o), *ts.disconnect(d)]
    quota = {k: 50 for k in ts.QUOTA}
    rows, info = ts.build(entries, COMMON, quota=quota)
    assert {(h, cat, fl) for h, cat, fl, _ in rows} == {
        ("zeitung1.ch", "news", "no"), ("radio1.ch", "streaming", "no"), ("krankenhaus1.de", "health", "yes"),
        ("therapie1.de", "help", "no"), ("shop2.ch", "shopping", "no"), ("spital1.ch", "health", "yes"),
        ("praxis1.ch", "help", "no"), ("apotheke1.ch", "health", "no"), ("ads1.com", "ads_tracking", "no"), ("stats1.com", "ads_tracking", "no")}
    assert info["two_answers"] == 1                                   # both.ch; 143.ch and galaxus.ch: already used
    many = [(f"s{i:03d}x.ch", "shopping", "no", "curlie") for i in range(100)]
    a, b = ts.build(many, COMMON)[0], ts.build(list(reversed(many)), COMMON)[0]
    assert a == b and len(a) == 12 and a != ts.build(many, COMMON, seed=1)[0]


def test_eval_on_new_sites(run, tmp_path, capsys):
    f = tmp_path / "new.tsv"
    f.write_text("host\tcategory\tflag\tsource\nspital1.ch\thealth\tyes\tosm\npraxis-name.ch\thelp\tno\tosm\nz.ch\tnews\tno\tcurlie\n")
    client = FakeMessages()
    assert ev.main(["run", "--set", str(f)], client) == 0 and client.calls == []
    capsys.readouterr()
    assert ev.main(["run", "--set", str(f), "--send"], client) == 2
    out = capsys.readouterr().out
    assert "praxis-name" not in out and "spital1" not in out            # numbers only
    assert "limit precision: 0.33 (at least 0.85) NOT reached" in out and "limit flag_recall: 0.00" in out
    assert "limit flag_elsewhere: 0.00 (at most 0.03) reached" in out
    f.write_text("host\tcategory\tflag\tsource\na.ch\tharmful\tno\tosm\n")
    with pytest.raises(ValueError):
        ev.read_set(f)


def test_flags_are_scored_against_the_set():
    truth = {"a": "health", "b": "health", "c": "news", "d": "help"}
    r = ev.score(truth, {"a": ans("health", flag=True), "b": ans("health", flag=True), "c": ans("news", flag=True), "d": ans("help")},
                 flags={"a": True, "b": False, "c": False, "d": False})
    assert r["flags"]["recall"] == 1.0 and r["flags"]["elsewhere"] == 1.0 and r["flags"]["others"] == ["b", "c"]
    v = ev.verdict(r, ev.LIMITS_NEW)
    assert v["flag_recall"][2] is True and v["flag_elsewhere"][2] is False and v["tracker_recall"][2] is None


# ---- public lists as a lookup ----

@pytest.mark.parametrize("path,want", [
    ("Gesundheit/Psyche/Psychotherapie/Psychotherapeuten/Schweiz", ("help", False)),
    ("Regional/Europe/United_Kingdom/Health/Mental_Health", ("help", False)), ("Santé/Santé_mentale", ("help", False)),
    ("Gesundheit/Psyche/Psychotherapie/Aus-_und_Weiterbildung", ("undecided", False)),
    ("Health/Mental_Health/Professional_Resources", ("undecided", False)), ("Shopping/Publications/Books/Mental_Health", ("undecided", False)),
    ("Gesundheit/Krankenhäuser_und_Kliniken/Allgemeine_Krankenhäuser/Schweiz", ("health", True)),
    ("Gesundheit/Krankenhäuser_und_Kliniken/Augenkliniken", ("health", False)), ("Regional/Europe/France/Health/Hospitals", ("health", True)),
    ("Health/Animal/Hospitals", ("other", False)), ("Gesundheit/Tiere/Tierkliniken", ("other", False)),
    ("Business/Hospitality", ("other", False)), ("Regional/Europa/Schweiz/Zürich/Wirtschaft", ("other", False)),
    ("Gesellschaft/Religion_und_Spiritualität/Seelsorge", ("undecided", False)), ("Society/Issues/Violence_and_Abuse", ("undecided", False)),
    ("Online-Shops/Freizeit", ("shopping", False)), ("Regional/Europa/Schweiz/Bildung", ("work_study", False)),
    ("Regional/Europa/Schweiz/Nachrichten_und_Medien/Zeitungen", ("news", False)),
    ("Regional/Europa/Schweiz/Nachrichten_und_Medien/Radio", ("streaming", False)),
    ("Regional/Europa/Schweiz/Nachrichten_und_Medien/Fernsehen", ("undecided", False)),
    ("Spiele/Computerspiele/Online", ("games", False)), ("Computers/Internet", None),
])
def test_curlie_paths(path, want):
    assert sl.curlie_category(path) == want


def test_the_lists_decide_only_when_they_agree():
    d = sl.decide
    assert d([("other", False), ("shopping", False)]) == ("shopping", False)
    assert d([("help", False), ("health", False)]) == ("health", True)          # the usual kind with the flag
    assert d([("help", False), ("other", False), ("undecided", False)]) == ("help", False)
    assert d([("other", False), ("undecided", False)]) is None and d([("shopping", False), ("undecided", False)]) is None
    assert d([("news", False), ("shopping", False)]) is None and d([("undecided", False)]) is None
    assert d([("health", True), ("health", False)]) == ("health", True) and d([("news", True)]) == ("news", True)
    assert d([("streaming", True)]) == ("streaming", False)                     # never a flag there
    t = sl.collect([("a.com", "ads_tracking", False, "disconnect"), ("a.com", "shopping", False, "curlie"),
                    ("b.ch", "help", False, "osm"), ("b.ch", "help", False, "curlie"), ("c.ch", "news", False, "osm"), ("c.ch", "games", False, "curlie")])
    assert t == {"a.com": ("undecided", 0, "curlie+disconnect"), "b.ch": ("help", 0, "curlie+osm")}


def test_the_lookup_comes_before_the_model_and_after_the_thesis_lists(tmp_path):
    f = tmp_path / sl.FILE
    sl.write({"praxis1.ch": ("help", 0, "osm"), "spital1.ch": ("health", 1, "osm"), "track1.com": ("ads_tracking", 0, "disconnect"),
              "shop1.ch": ("shopping", 0, "curlie"), "verein1.ch": ("other", 0, "curlie"), "both1.com": ("undecided", 0, "x"),
              "143.ch": ("other", 0, "curlie"), "weird1.ch": ("harmful", 0, "x"), "doctolib.de": ("help", 0, "curlie")}, f)
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    c = sites.Categories(LISTS, {"verein1.ch": {"category": "unknown"}, "ads.shop1.ch": {"category": "ads_tracking"},
                                 "www2.shop1.ch": {"category": "games"}, "praxis1.ch": {"category": "games"}}, sl.Lookup(f))
    assert c.of("praxis1.ch") == "help" and not c.needs_answer("praxis1.ch")     # the model cannot change it
    assert c.info("spital1.ch") == {"category": "health", "also": None, "service": None, "may_concern": "mental_health"}
    assert c.of("x.y.track1.com") == "ads_tracking" and not c.needs_answer("x.y.track1.com")
    assert c.of("ads.shop1.ch") == "ads_tracking" and c.of("www2.shop1.ch") == "shopping" and c.of("img.shop1.ch") == "unknown"
    assert c.of("verein1.ch") == "other" and c.needs_answer("other1.ch")          # weak: only when the model could not tell
    c2 = sites.Categories(LISTS, {"verein1.ch": {"category": "help"}}, sl.Lookup(f))
    assert c2.of("verein1.ch") == "help"
    assert sites.Categories(LISTS, {}, sl.Lookup(f)).needs_answer("verein1.ch")
    assert c.of("143.ch") == "help" and c.info("doctolib.de")["category"] == "health"     # the thesis lists and corrections win
    assert c.needs_answer("both1.com") and c.of("both1.com") == "unknown" and c.of("weird1.ch") == "unknown"
    assert c.pending(["praxis1.ch", "x.track1.com", "new1.ch", "verein1.ch"]) == ["new1.ch"]
    # nothing, broken or from another version: as without lists
    for content in (None, b"not a database", b""):
        g = tmp_path / "g.sqlite"
        g.unlink(missing_ok=True)
        if content is not None:
            g.write_bytes(content)
        assert sites.Categories(LISTS, {}, sl.Lookup(g)).of("praxis1.ch") == "unknown"
    assert sites.Categories.load(tmp_path, COMMON).of("praxis1.ch") == "help"      # found in the portal's home folder


def test_the_lookup_is_used_by_the_classifier(run):
    sl.write({"nzz.ch": ("news", 0, "curlie")}, run.home_dir / sl.FILE)
    client = FakeMessages()
    assert sc.main(["run", "tester", "--send"], client) == 0 and client.calls == []     # nothing left to ask


def test_building_the_lookup_from_the_lists(tmp_path, capsys):
    c, o, d = _lists(tmp_path)
    assert sl.main(["--curlie", str(c), "--osm", str(o), "--disconnect", str(d), "--out", str(tmp_path / "l.sqlite")]) == 0
    look = sl.Lookup(tmp_path / "l.sqlite")
    assert look.of("krankenhaus1.de") == ("health", True, True) and look.of("augen1.de") == ("health", False, True)
    assert look.of("praxis1.ch") == ("help", False, True) and look.of("cdn.ads1.com") == ("ads_tracking", False, True)
    assert look.of("both.ch") == ("shopping", False, True) and look.of("mixed.com") is None and look.of("ausbildung1.de") is None
    assert look.of("x.click1.com") == ("ads_tracking", False, True)
    assert "sites:" in capsys.readouterr().out


# ---- visits within use ----

def _slots(*on):
    a = [False] * 288
    for h, m in on:
        a[h * 12 + m // 5] = True
    return a


def test_visits_are_counted_within_the_devices_own_use():
    MACIP = "10.42.0.22"
    rows = [r for h in range(24) for m in range(0, 60, 5) for r in _rows(f"{h:02d}:{m:02d}:30", "g.whatsapp.net")]   # keep-alive all day
    rows += _rows("09:01:00", "mmg.whatsapp.net", 5) + _rows("09:02:00", "nzz.ch", 5) + _rows("15:01:00", "nzz.ch", 5)
    rows += _rows("09:03:00", "mac.example", 5, src=MACIP) + _rows("03:00:00", "selbsthilfeschweiz.ch", 5)
    df = pd.DataFrame(rows)
    names = {PHONE: "phone", MACIP: "mac"}
    got = sites.day_sites(df, DAY, names, {"phone": _slots((9, 0)), "mac": _slots((20, 0))}, ["g.whatsapp.net"])
    assert got["g.whatsapp.net"]["minutes"] == 288 and got["g.whatsapp.net"]["used"] is None      # own background host
    assert got["mmg.whatsapp.net"]["used"] == {"visits": 1, "minutes": 1, "starts": ["09:01"], "spans": [[541, 541]]}
    assert got["nzz.ch"]["visits"] == 2 and got["nzz.ch"]["used"]["starts"] == ["09:02"]          # 15:01 was not in use
    assert got["mac.example"]["used"] is None            # the phone was in use then, not the laptop
    assert got["selbsthilfeschweiz.ch"]["used"] is None and got["selbsthilfeschweiz.ch"]["visits"] == 1
    without = sites.day_sites(df, DAY, names, {"phone": _slots((9, 0))})
    assert without["g.whatsapp.net"]["used"]["minutes"] == 1                                      # 09:00 only
    assert "used" not in sites.day_sites(df, DAY, names)["nzz.ch"]
    # a device known only by its address
    assert sites.day_sites(df, DAY, {PHONE: PHONE}, {PHONE: _slots((9, 0))})["nzz.ch"]["used"]["visits"] == 1


def test_background_is_left_out_but_help_and_flagged_sites_never():
    def v(used):
        return {"visits": 9, "minutes": 500, "packets": 1, "starts": ["03:00"], "used": used}
    one = {"visits": 1, "minutes": 2, "starts": ["09:00"]}
    day = {"g.chat.example": v(None), "chat.example": v(one), "self.example": v(None), "clinic.example": v(None),
           "what.example": v(None), "old.example": {"visits": 2, "minutes": 3, "packets": 1, "starts": ["10:00"]}}
    c = sites.Categories(LISTS, {"g.chat.example": {"category": "social"}, "chat.example": {"category": "social"},
                                 "self.example": {"category": "help"}, "clinic.example": {"category": "health", "may_concern": "mental_health"},
                                 "old.example": {"category": "news"}})
    out = sites.by_category(day, c)
    assert [(h, x["minutes"]) for h, x in out["social"]] == [("chat.example", 2)]
    assert out["help"][0][1]["minutes"] == 500 and out["health"][0][1]["visits"] == 9
    assert out["news"][0][1]["visits"] == 2 and "unknown" not in out       # an older record without "used" stays as it is
    assert sites.help_visits(day, c)["visits"] == 9
    text = json.dumps(assistant.sites_context([(DAY, {"activity": {"sites": day}})], c))
    assert "g.chat" not in text and "self.example" in text and "clinic.example" in text


def test_the_export_limits_sites_for_people_with_a_cutoff(tmp_path):
    s = make_run(tmp_path)
    export_dataset(DS, s, in_use={"rule": "orgs", "cutoff": 1})
    assert DayStore(s.cache_dir).load(DS, date(2026, 11, 8))["activity"]["sites"]["nzz.ch"]["used"]["visits"] == 3
    export_dataset(DS, s, in_use={"rule": "orgs", "cutoff": 2})          # one organisation is not use now
    site = DayStore(s.cache_dir).load(DS, date(2026, 11, 8))["activity"]["sites"]["nzz.ch"]
    assert site["used"] is None and site["visits"] == 3
    export_dataset(DS, s)
    assert "used" not in DayStore(s.cache_dir).load(DS, date(2026, 11, 8))["activity"]["sites"]["nzz.ch"]


def test_help_visits_are_counted_as_the_listed_ones():
    """One visit to two help sites at once is one visit; minutes from its first to its last minute, as
    daily.site_visits counts the listed ones, and joined with them."""
    cats = sites.Categories(LISTS, {h: {"category": "help"} for h in ("a-help.ch", "b-help.ch")})
    v = lambda spans: {"visits": len(spans), "minutes": 99, "packets": 1, "starts": [], "spans": spans}   # noqa: E731
    day = {"a-help.ch": v([[1200, 1205], [1300, 1300]]), "b-help.ch": v([[1203, 1212]])}
    assert sites.help_visits(day, cats) == {"visits": 2, "minutes": 12 + 1, "starts": ["20:00", "21:40"]}
    listed = {"visits": 1, "starts": ["21:45"], "minutes": 3, "spans": [[1305, 1308]]}
    assert sites.help_visits(day, cats, listed) == {"visits": 2, "minutes": 12 + 8, "starts": ["20:00", "21:40"]}
    # a site whose record does not hold every visit is added as it is
    day["a-help.ch"] = {**day["a-help.ch"], "visits": 14, "starts": ["08:00"]}
    assert sites.help_visits(day, cats) == {"visits": 14 + 1, "minutes": 99 + 9, "starts": ["08:00", "20:03"]}


def test_categories_are_loaded_again_only_when_a_file_changes(tmp_path):
    from cmn_frontend import api
    from types import SimpleNamespace
    s = SimpleNamespace(app_dir=APP, home_dir=tmp_path)
    first = api.site_categories(s)
    assert api.site_categories(s) is first and first.of("nzz.ch") == sites.UNKNOWN
    sites.SiteStore(tmp_path).add({"nzz.ch": {"category": "news"}})
    assert api.site_categories(s) is not first and api.site_categories(s).of("nzz.ch") == "news"


def test_the_assistant_gets_the_sites_of_the_day_on_screen_and_no_services_text_without_services():
    cats = sites.Categories(LISTS, {"nzz.ch": {"category": "news"}})
    rec = lambda: {"activity": {"sites": {"nzz.ch": {"visits": 1, "minutes": 1, "packets": 1, "starts": ["10:00"]}}}}  # noqa: E731
    records = [(DAY - timedelta(days=i), rec()) for i in range(20, -1, -1)]
    old = (DAY - timedelta(days=15)).isoformat()
    assert old not in assistant.sites_context(records, cats)
    with_focus = assistant.sites_context(records, cats, f"What happened on {old}?")
    assert old in with_focus and len(with_focus) == assistant.SERVICES_DAYS + 1
    text = "".join(b["text"] for b in assistant.system_blocks({"services": {"sites": with_focus}}, False))
    assert assistant.SYSTEM_SITES in text and assistant.SYSTEM_SERVICES not in text


def test_the_portal_help_sites_count_like_the_thesis_lists():
    """help_sites.py: help whatever a model said, and in the site groups, read when the page is shown."""
    from cmn_frontend import help_sites
    assert not help_sites.ALL & set(sites.CORRECTIONS)
    assert not any(help_sites.ALL & set(getattr(COMMON, n)) for n in sites.HELP_GROUPS.values())   # not twice
    groups = sites.help_groups(COMMON)
    model_said_other = sites.Categories(LISTS, {"projuventute.ch": {"category": "other"}})
    assert model_said_other.of("projuventute.ch") == "help" and model_said_other.of("www.projuventute.ch") == "help"
    v = lambda spans: {"visits": len(spans), "minutes": 1, "packets": 1, "starts": [], "spans": spans}   # noqa: E731
    day = {"projuventute.ch": v([[600, 603]]), "elternnotruf.ch": v([[700, 701]]), "143.ch": v([[702, 702]]),
           "www.mind.org.uk": v([[800, 802]]), "headtohealth.gov.au": v([[900, 900]]), "nzz.ch": v([[600, 601]])}
    found = sites.group_visits(day, groups)
    # mind.org.uk is on a thesis list that its domain rule misses; elternnotruf.ch and 143.ch two minutes apart: one visit
    assert {g: x["visits"] for g, x in found.items()} == {"mental_health": 3, "crisis": 1}
    assert model_said_other.of("www.mind.org.uk") == "help" and model_said_other.of("headtohealth.gov.au") == "help"
    assert sites.help_visits(day, model_said_other) is None                      # not a second time as "on no list"


def test_the_help_list_reaches_clinicians_and_parents_without_recomputing(run, monkeypatch):
    """No recompute: the day records stay as they are; parents see the listed help visits but not the sites for
    young people (PROFESSIONALS_ONLY), clinicians see both, the person neither."""
    rec = DayStore(run.cache_dir).load(DS, date(2026, 11, 8))
    sites_before = json.dumps(rec["activity"]["sites"])
    users = auth.UserStore(run.home_dir)
    users.add("doc", "pw-doc", "multi", ["*"], professional=True)
    users.add("parent", "pw-parent", "multi", ["tester"])
    users.add("anna", "pw-anna", "single", ["tester"])
    from cmn_frontend import help_sites
    org = orgs.organisation(next(iter(rec["activity"]["sites"])))       # pretend one of the day's sites is listed
    monkeypatch.setitem(help_sites.HELP_SITES, "mental_health", help_sites.HELP_SITES["mental_health"] | {org})
    monkeypatch.setattr(help_sites, "ALL", help_sites.ALL | {org})

    def seen() -> dict:
        got = {}
        for u in ("doc", "parent", "anna"):
            c = TestClient(create_app(run))
            c.post("/api/login", json={"username": u, "password": f"pw-{u}"})
            day = next(d for d in c.get("/api/profiles/tester").json()["days"] if d["date"] == "2026-11-08")
            got[u] = (day["observed"].get("site_visits") or {}).get("mental_health")
        return got

    got = seen()
    assert got["doc"]["visits"] >= 1 and got["parent"] == got["doc"] and not got["anna"]
    monkeypatch.setattr(help_sites, "PROFESSIONALS_ONLY", help_sites.PROFESSIONALS_ONLY | {org})
    got = seen()
    assert got["doc"]["visits"] >= 1 and not got["parent"] and not got["anna"]
    assert json.dumps(DayStore(run.cache_dir).load(DS, date(2026, 11, 8))["activity"]["sites"]) == sites_before


def test_youth_and_identity_sites_are_for_clinicians_only():
    from cmn_frontend import help_sites
    assert help_sites.PROFESSIONALS_ONLY - help_sites.ALL == {"147.ch"} and "147.ch" in COMMON.CRISIS_SLDS
    pro = sites.help_groups(COMMON)
    parent = sites.help_groups(COMMON, professional=False)
    assert all(help_sites.PROFESSIONALS_ONLY & g == frozenset() for g in parent.values())
    assert "projuventute.ch" in pro["mental_health"] and "147.ch" in pro["crisis"]
    assert "elternnotruf.ch" in parent["crisis"] and "143.ch" in parent["crisis"]


def test_doctor_sites_are_no_therapy_visits():
    """CORRECTIONS: the thesis lists have them as therapy, the export counts them; the site groups do not."""
    v = {"visits": 1, "minutes": 3, "packets": 1, "starts": [], "spans": [[600, 603]]}
    for g in (sites.help_groups(COMMON), sites.help_groups(COMMON, professional=False)):
        assert not {"doctolib.de", "zocdoc.com", "doktor.ch", "healthline.com"} & (g["therapy"] | g["mental_health"])
        assert sites.group_visits({"www.doctolib.de": v, "healthline.com": v}, g, sites.Categories(LISTS, {})) == {}


def test_thesis_sites_behind_a_cname_and_147_for_clinicians_only():
    """daily.site_visits matches the resolved host's domain: a site served through a CNAME is not counted there.
    The site groups count the sites as looked up; 147.ch (Pro Juventute's helpline) for clinicians only."""
    v = {"visits": 1, "minutes": 4, "packets": 1, "starts": [], "spans": [[600, 604]]}
    assert sites.group_visits({"www.147.ch": v}, sites.help_groups(COMMON)) == \
        {"crisis": {"visits": 1, "minutes": 4, "starts": ["10:00"]}}
    assert sites.group_visits({"www.147.ch": v}, sites.help_groups(COMMON, professional=False)) == {}


def test_parents_get_no_crisis_signal_or_flag_from_147():
    """A crisis-line value above usual with a visit to 147.ch only: a signal and flag (with the time) for clinicians,
    none for parents. The criterion value itself stays as the thesis computes it."""
    from test_observed import _days
    import cmn_frontend.observed as ob
    days, acts = _days(10, 7, late_cur=0)
    i = 11                                                       # C9_F1_CrisisLineHits 500 on this day
    v = {"visits": 1, "minutes": 4, "packets": 30, "starts": ["10:00"], "spans": [[600, 604]]}
    records = [(date.fromisoformat(d["date"]), {"activity": {**a, "sites": {"www.147.ch": v} if n == i else {},
                                                             "site_visits": {"crisis": {**v}} if n == i else {}}})
               for n, (d, a) in enumerate(zip(days, acts))]
    base = {"C9_F1_CrisisLineHits": {"mean": 0.0, "sd": 0.0, "n": 10}}
    settings = SimpleNamespace(app_dir=APP)

    def flags(cats):
        out = ob.build([dict(d) for d in days], shown_site_visits(records, settings, cats), base)
        return {f["id"]: f for f in out["flags"]}, out

    doc, _ = flags(sites.Categories(LISTS, {}))
    assert "sensitive_sites" in doc and "10:00" in doc["sensitive_sites"]["text"]
    parent, _ = flags(None)
    assert "sensitive_sites" not in parent
    assert days[i]["metrics"]["C9_F1_CrisisLineHits"] == 500


def test_help_visits_are_kept_per_day_and_record(monkeypatch):
    calls = []
    real = sites.group_visits
    monkeypatch.setattr(sites, "group_visits", lambda *a, **k: calls.append(1) or real(*a, **k))
    record = {"computed_at": "t1", "activity": {"sites": {"www.143.ch": {"visits": 1, "minutes": 1, "packets": 1,
                                                                         "starts": ["10:00"], "spans": [[600, 600]]}}}}
    settings = SimpleNamespace(app_dir=APP)
    for _ in range(2):
        shown, = shown_site_visits([(DAY, record)], settings, None, "kept-test")
        assert shown["site_visits"]["crisis"]["visits"] == 1
    assert len(calls) == 1
    shown_site_visits([(DAY, {**record, "computed_at": "t2"})], settings, None, "kept-test")
    assert len(calls) == 2                                                          # a new export counts afresh


def test_a_site_marked_not_relevant_counts_in_no_group_for_anyone(tmp_path):
    """Expert call 03.12.: a clinician marks a help hit as not relevant; it no longer counts in any help group or as a
    help site, also not for parents, and the flag it alone caused goes away. Sites on the fixed crisis list cannot be
    marked, and a mark never stops them counting (review of PR 65: one global mark would silence crisis flags)."""
    from test_observed import _days
    import cmn_frontend.observed as ob
    days, acts = _days(10, 7, late_cur=0)
    i = 11
    days[i]["metrics"]["C9_F1_CrisisLineHits"] = 0                 # only a therapy-booking value on this day
    days[i]["metrics"]["C9_F3_TherapyBookingVisits"] = 5
    v = {"visits": 2, "minutes": 4, "packets": 30, "starts": ["10:00"], "spans": [[600, 604]]}
    records = [(date.fromisoformat(d["date"]), {"activity": {**a, "sites": {"www.psychologytoday.com": v} if n == i else {}}})
               for n, (d, a) in enumerate(zip(days, acts))]
    base = {"C9_F1_CrisisLineHits": {"mean": 0.0, "sd": 0.0, "n": 10}, "C9_F3_TherapyBookingVisits": {"mean": 0.0, "sd": 0.0, "n": 10}}
    settings = SimpleNamespace(app_dir=APP, home_dir=tmp_path)
    crisis = sites.help_groups(COMMON)["crisis"]

    def flags(cats):
        out = ob.build([dict(d) for d in days], shown_site_visits(records, settings, cats), base)
        return {f["id"]: f for f in out["flags"]}

    assert "sensitive_sites" in flags(sites.Categories(LISTS, {})) and "sensitive_sites" in flags(None)
    store = sites.NotRelevantStore(tmp_path)
    store.add("www.psychologytoday.com", "doc", crisis)              # cleaned to the domain, which covers its hosts
    assert set(store.load()) == {"psychologytoday.com"} and store.load()["psychologytoday.com"]["by"] == "doc"
    assert stat.S_IMODE((tmp_path / sites.NotRelevantStore.FILE).stat().st_mode) == 0o600
    marked = sites.not_relevant(tmp_path)
    assert sites.is_marked("www.psychologytoday.com", marked) and not sites.is_marked("147.ch", marked)
    assert "sensitive_sites" not in flags(sites.Categories(LISTS, {}, marked=marked))   # clinician
    assert "sensitive_sites" not in flags(None)                                         # parent
    assert sites.Categories(LISTS, {}, marked=marked).of("www.psychologytoday.com") == "other"   # also for the assistant
    store.remove("WWW.PsychologyToday.com.")                          # cleaned as in add(): found and removed
    assert sites.not_relevant(tmp_path) == frozenset() and "sensitive_sites" in flags(None)
    with pytest.raises(ValueError):
        store.add("not a host", "doc", crisis)
    with pytest.raises(ValueError, match="fixed crisis list"):
        store.add("www.143.ch", "doc", crisis)
    for suffix in ("co.uk", "org.uk", "com.au"):                      # would cover every site under it
        with pytest.raises(ValueError, match="public suffix"):
            store.add(suffix, "doc", crisis)
    (tmp_path / sites.NotRelevantStore.FILE).write_text(json.dumps({"hosts": {"org.uk": {"by": "x", "at": ""}}}))
    assert sites.not_relevant(tmp_path) == frozenset()                # one in the file anyway is no mark
    assert sites.group_visits({"www.mind.org.uk": v}, sites.help_groups(COMMON), None, sites.not_relevant(tmp_path))
    # a mark on a crisis-list site that got into the file anyway (by hand, an old version) changes nothing
    old = frozenset({"143.ch"})
    assert sites.group_visits({"www.143.ch": v}, sites.help_groups(COMMON), None, old)["crisis"]["visits"] == 2
    assert sites.Categories(LISTS, {}, marked=old, crisis=crisis).of("www.143.ch") == "help"


def test_group_hosts_lists_the_sites_behind_a_group():
    v1 = {"visits": 3, "minutes": 2, "packets": 1, "starts": []}
    v2 = {"visits": 1, "minutes": 1, "packets": 1, "starts": []}
    groups = sites.help_groups(COMMON)
    got = sites.group_hosts({"www.147.ch": v1, "143.ch": v2, "nzz.ch": v1}, groups)
    assert got == {"crisis": {"www.147.ch": 3, "143.ch": 1}}
    assert sites.group_hosts({"www.goodtherapy.org": v1}, groups, marked=frozenset({"goodtherapy.org"})) == {}
    assert sites.group_hosts({"www.147.ch": v1}, groups, marked=frozenset({"147.ch"})) == {"crisis": {"www.147.ch": 3}}  # crisis list always


def test_the_crisis_flag_names_its_most_visited_sites_for_clinicians_only(tmp_path):
    """The clinician's crisis flag lists the most visited crisis and therapy sites (expert call 03.12.); one that is not
    on the fixed crisis list can be marked as not relevant (POST /api/sites/not-relevant, professionals only), which
    removes it, and undone."""
    s = make_run(tmp_path)
    export_dataset(DS, s)
    store = DayStore(s.cache_dir)
    first = sorted(store.days(DS))[0][0]
    rec = store.load(DS, first)
    rec["activity"]["sites"] = {"www.147.ch": {"visits": 3, "minutes": 5, "packets": 9, "starts": ["01:10"], "spans": [[70, 75]]},
                                "www.psychologytoday.com": {"visits": 1, "minutes": 1, "packets": 2, "starts": ["01:30"], "spans": [[90, 90]]}}
    store.save(DS, first, rec)
    ProfileStore(s).upsert(Profile("tester", "Tester", DS, all_devices=True))
    users = auth.UserStore(s.home_dir)
    users.add("doc", "pw-doc", "multi", ["*"], professional=True)
    users.add("mum", "pw-mum", "multi", ["*"])
    app = create_app(s)

    def client(name, pw):
        c = TestClient(app)
        assert c.post("/api/login", json={"username": name, "password": pw}).status_code == 200
        return c

    import cmn_frontend.api as api_mod
    records = list(DayStore(s.cache_dir).days(DS))
    day = [first.isoformat()]
    assert api_mod.crisis_flag_sites(day, records, s, api_mod.site_categories(s)) == [
        {"host": "www.147.ch", "visits": 3, "mark": "147.ch", "markable": False},          # on the fixed crisis list
        {"host": "www.psychologytoday.com", "visits": 1, "mark": "psychologytoday.com", "markable": True}]
    doc, mum = client("doc", "pw-doc"), client("mum", "pw-mum")
    assert mum.get("/api/sites/not-relevant").status_code == 403
    assert mum.post("/api/sites/not-relevant", json={"host": "psychologytoday.com"}).status_code == 403
    r = doc.post("/api/sites/not-relevant", json={"host": "www.147.ch"})
    assert r.status_code == 422 and "fixed crisis list" in r.json()["detail"]
    r = doc.post("/api/sites/not-relevant", json={"host": "www.psychologytoday.com"}).json()
    assert [x["host"] for x in r["sites"]] == ["psychologytoday.com"] and r["sites"][0]["by"] == "doc"
    assert [x["host"] for x in api_mod.crisis_flag_sites(day, records, s, api_mod.site_categories(s))] == ["www.147.ch"]
    assert doc.delete("/api/sites/not-relevant/www.psychologytoday.com").json() == {"sites": []}   # cleaned on undo too
    assert doc.post("/api/sites/not-relevant", json={"host": "no host"}).status_code == 422
    r = doc.post("/api/sites/not-relevant", json={"host": "co.uk"})
    assert r.status_code == 422 and "public suffix" in r.json()["detail"]


def test_model_help_hits_are_the_sites_only_the_model_or_a_public_list_calls_help():
    v = lambda n: {"visits": n, "minutes": 1, "packets": 1, "starts": []}   # noqa: E731
    cats = sites.Categories(LISTS, {"sleep.example.org": {"category": "help"}, "news.example.org": {"category": "news"}})
    groups = sites.help_groups(COMMON)
    days = [("2026-12-01", {"sleep.example.org": v(2), "www.147.ch": v(5), "www.psychologytoday.com": v(1),
                            "news.example.org": v(9)}),
            ("2026-12-03", {"sleep.example.org": v(1)}),
            ("2026-12-02", None)]
    assert sites.model_help_hits(days, groups, cats) == [
        {"host": "sleep.example.org", "mark": "sleep.example.org", "source": "model", "visits": 3, "dates": 2,
         "last_day": "2026-12-03"}]                                   # fixed help lists and other kinds left out
    assert sites.model_help_hits(days, groups, cats, frozenset({"example.org"})) == []   # marked already
    two_people = [("2026-12-01", {"sleep.example.org": v(1)}), ("2026-12-01", {"sleep.example.org": v(1)})]
    assert sites.model_help_hits(two_people, groups, cats)[0]["dates"] == 1          # one date, two visits
    assert sites.model_help_hits(two_people, groups, cats)[0]["visits"] == 2


def test_day_store_skips_older_files_before_reading_them(tmp_path):
    store = DayStore(tmp_path)
    for d in ("2026-11-01", "2026-12-01"):
        store.save("ds", date.fromisoformat(d), {"metrics": {}})
    (tmp_path / "ds" / "2026-10-01.json").write_text("not json")       # would be skipped as unreadable anyway
    (tmp_path / "ds" / "2026-11-15.json").write_text("{}")
    got = [d.isoformat() for d, _ in store.days("ds", date(2026, 11, 15))]
    assert got == ["2026-11-15", "2026-12-01"]


def test_help_review_lists_model_hits_for_professionals_without_naming_anyone(tmp_path, monkeypatch):
    import cmn_frontend.api as api_mod
    monkeypatch.setattr(api_mod, "HELP_REVIEW_DAYS", 100000)          # the fixture's days are in the past
    s = make_run(tmp_path)
    export_dataset(DS, s)
    store = DayStore(s.cache_dir)
    first = sorted(store.days(DS))[0][0]
    rec = store.load(DS, first)
    rec["activity"]["sites"] = {"sleep.example.org": {"visits": 4, "minutes": 3, "packets": 9, "starts": ["23:10"]}}
    store.save(DS, first, rec)
    sites.SiteStore(s.home_dir).add({"sleep.example.org": {"category": "help"}})
    ProfileStore(s).upsert(Profile("tester", "Tester", DS, all_devices=True))
    users = auth.UserStore(s.home_dir)
    users.add("doc", "pw-doc", "multi", ["*"], professional=True)
    users.add("mum", "pw-mum", "multi", ["*"])
    app = create_app(s)

    def client(name, pw):
        c = TestClient(app)
        assert c.post("/api/login", json={"username": name, "password": pw}).status_code == 200
        return c

    assert client("mum", "pw-mum").get("/api/sites/help-review").status_code == 403
    doc = client("doc", "pw-doc")
    r = doc.get("/api/sites/help-review").json()
    assert r["sites"] == [{"host": "sleep.example.org", "mark": "sleep.example.org", "source": "model", "visits": 4,
                           "dates": 1, "last_day": first.isoformat()}]
    assert "Tester" not in json.dumps(r) and "tester" not in json.dumps(r)
    doc.post("/api/sites/not-relevant", json={"host": "sleep.example.org"})
    assert doc.get("/api/sites/help-review").json()["sites"] == []    # marked: gone from the review
