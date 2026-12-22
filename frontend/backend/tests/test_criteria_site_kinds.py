"""Variant (CMN_CRITERIA_SITE_KINDS): the site classification's "social" in the network metrics (F1, F2), next to the
thesis list; a day is computed again when one of its sites gets another kind."""

import importlib
from datetime import date

import pandas as pd

from cmn_frontend import daily, sites
from cmn_frontend.export import export_dataset
from cmn_frontend.settings import REPO_ROOT
from cmn_frontend.store import DayStore
from fixtures import DS, make_run

APP = REPO_ROOT / "app_pcap_to_dsm5" / "app"
daily.load_metric_code(APP)
COMMON = importlib.import_module("metrics.common")
PHONE = "10.42.0.21"


def _rows(host, n=1, dns=False):
    return [{"Timestamp": pd.Timestamp("2026-12-01 20:00"), "Source IP": PHONE, "Destination IP": "8.8.4.4",
             "Source Port": 50000, "Destination Port": 443, "IsDNS": dns, "ResolvedHost": host}] * n


def test_the_column_name_is_the_metric_codes():
    assert sites.SITE_KIND_COL == COMMON.SITE_KIND_COL


def test_site_kinds_per_row():
    cats = sites.Categories(sites.fixed_lists(COMMON), {"mastodon.example": {"category": "social"},
                                                       "notes.example": {"category": "work_study"},
                                                       "shop.example": {"category": "shopping"}})
    df = pd.DataFrame(_rows("www.mastodon.example", 2) + _rows("notes.example") + _rows("shop.example")
                      + _rows("web.whatsapp.com") + _rows("unknown.example") + _rows("mastodon.example", dns=True)
                      + _rows(None))
    # web.whatsapp.com: a host of a listed domain needs an answer (Categories.of); the thesis list counts its domain anyway
    assert sites.site_kinds(df, cats).tolist() == ["social", "social", None, None, None, None, None, None]
    assert sites.kinds_of(["mastodon.example", "shop.example", "notes.example"], cats) == {
        "mastodon.example": "social"}                     # work_study counts nowhere in the criteria


def _day(s):
    return DayStore(s.cache_dir).load(DS, date(2026, 11, 8))


def test_export_uses_the_kinds_only_when_switched_on(tmp_path, monkeypatch):
    s = make_run(tmp_path)
    export_dataset(DS, s)
    off = _day(s)
    assert off["site_kinds"] is None and off["metrics"]["F1_DistinctSocial"] == 0

    monkeypatch.setenv("CMN_CRITERIA_SITE_KINDS", "1")
    stats = export_dataset(DS, s)
    assert stats["computed"] == 2 and _day(s)["site_kinds"] == {}            # nothing known yet: same values
    assert _day(s)["metrics"]["F1_DistinctSocial"] == 0
    assert export_dataset(DS, s)["cached"] == 2

    sites.SiteStore(s.home_dir).add({"nzz.ch": {"category": "social"}})      # the classifier answered
    assert export_dataset(DS, s)["computed"] == 2
    on = _day(s)
    assert on["site_kinds"] == {"nzz.ch": "social"} and on["metrics"]["F1_DistinctSocial"] == 1

    monkeypatch.delenv("CMN_CRITERIA_SITE_KINDS")
    assert export_dataset(DS, s)["computed"] == 2 and _day(s)["site_kinds"] is None   # back to the thesis lists


def test_a_change_of_kinds_recomputes_that_day_only(tmp_path, monkeypatch):
    # the kinds count only in F1/F2, which no later day reads from its history (review of PR 76)
    s = make_run(tmp_path)
    monkeypatch.setenv("CMN_CRITERIA_SITE_KINDS", "1")
    sites.SiteStore(s.home_dir).add({"nzz.ch": {"category": "social"}})
    export_dataset(DS, s)
    store, first = DayStore(s.cache_dir), date(2026, 11, 8)
    rec = store.load(DS, first)
    store.save(DS, first, {**rec, "site_kinds": {}})                        # as before the classifier answered
    stats = export_dataset(DS, s)
    assert stats["computed"] == 1 and stats["cached"] == 1
    assert store.load(DS, first)["site_kinds"] == {"nzz.ch": "social"}
