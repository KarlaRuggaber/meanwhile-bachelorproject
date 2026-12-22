"""Self-harm forums cannot be measured from hostnames: no login and no assistant gets a number, also not one
stored before 01.12.2026 (the evaluation's tables hold reddit.com packets)."""

import json
from datetime import date

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from cmn_frontend import api, assistant, auth, daily, fasl, observed
from cmn_frontend.api import create_app
from cmn_frontend.export import export_dataset
from cmn_frontend.profiles import Profile, ProfileStore
from cmn_frontend.settings import REPO_ROOT
from cmn_frontend.store import DayStore
from fixtures import DS, make_run

KEY = "C9_F4_SelfHarmForumVisits"


@pytest.fixture
def run(tmp_path):
    s = make_run(tmp_path)
    export_dataset(DS, s)
    for d in (date(2026, 11, 8), date(2026, 11, 9)):          # as an old record or table has it
        rec = DayStore(s.cache_dir).load(DS, d)
        rec["metrics"][KEY] = 647397.0
        DayStore(s.cache_dir).save(DS, d, rec)
    ProfileStore(s).upsert(Profile("tester", "Tester", DS, all_devices=True))
    return s


def test_new_records_have_no_value(tmp_path):
    s = make_run(tmp_path)
    export_dataset(DS, s)
    assert DayStore(s.cache_dir).load(DS, date(2026, 11, 8))["metrics"][KEY] is None


def test_nobody_gets_an_old_number(run):
    users = auth.UserStore(run.home_dir)
    users.add("doc", "pw-doc", "multi", ["*"], professional=True)
    users.add("parent", "pw-parent", "multi", ["tester"])
    users.add("anna", "pw-anna", "single", ["tester"])
    for u in ("doc", "parent", "anna"):
        c = TestClient(create_app(run))
        c.post("/api/login", json={"username": u, "password": f"pw-{u}"})
        r = c.get("/api/profiles/tester")
        assert r.status_code == 200 and "647397" not in r.text
        assert "647397" not in c.get("/api/profiles/tester/days/2026-11-08").text
        if u != "anna":
            assert all(KEY in d["metrics"] and d["metrics"][KEY] is None for d in r.json()["days"])   # listed as not measurable
            assert KEY not in r.json()["baseline_stats"]


def test_the_assistant_gets_no_number_and_says_why(run):
    cfg = fasl.load_config(run.fasl_config)
    tl = api.build_timeline(ProfileStore(run).get("tester"), run, cfg)
    ctx = json.dumps(assistant.build_context(tl, cfg, False, {}))
    assert "647397" not in ctx and "reddit" not in ctx and "cannot be measured" in ctx


def test_scores_and_flags_do_not_depend_on_it(run):
    cfg = fasl.load_config(run.fasl_config)
    p = ProfileStore(run).get("tester")
    a = api.build_timeline(p, run, cfg)
    for d in (date(2026, 11, 8), date(2026, 11, 9)):
        rec = DayStore(run.cache_dir).load(DS, d)
        rec["metrics"][KEY] = None
        DayStore(run.cache_dir).save(DS, d, rec)
    b = api.build_timeline(p, run, cfg)
    assert [d["L"] for d in a["days"]] == [d["L"] for d in b["days"]] and a["gate"] == b["gate"]
    assert a["observed"]["flags"] == b["observed"]["flags"] and a == b


def test_reddit_traffic_gives_no_value_end_to_end():
    daily.load_metric_code(REPO_ROOT / "app_pcap_to_dsm5" / "app")
    df = pd.DataFrame({"SLD": ["reddit.com"] * 50, "ResolvedHost": ["alb.reddit.com"] * 50})
    import importlib
    value, _ = importlib.import_module("metrics.common")._fn_self_harm_forum_visits(df)
    assert value != value and observed.measurable({KEY: 143.0, "C9_F1_CrisisLineHits": 2.0}) == {KEY: None, "C9_F1_CrisisLineHits": 2.0}
