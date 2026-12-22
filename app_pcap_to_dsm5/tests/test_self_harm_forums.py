"""C9_F4 self-harm forum visits: only from page addresses, never from a hostname (01.12.2026). Run from
app_pcap_to_dsm5/: python -m pytest tests
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from metrics import common  # noqa: E402


def _value(**cols):
    return common._fn_self_harm_forum_visits(pd.DataFrame(cols))[0]


@pytest.mark.parametrize("host", ["alb.reddit.com", "www.reddit.com", "i.redd.it", "www.selbsthilfeschweiz.ch", "www.nzz.ch"])
def test_a_hostname_alone_says_nothing(host):
    sld = ".".join(host.split(".")[-2:])
    value = _value(SLD=[sld] * 143, ResolvedHost=[host] * 143)
    assert np.isnan(value)                                   # not available, and not 0 either


def test_page_addresses_still_count():
    urls = ["https://www.reddit.com/r/selfharm/", "https://www.reddit.com/r/cooking/", "https://www.reddit.com/r/SuicideWatch", None]
    assert _value(SLD=["reddit.com"] * 4, URL=urls) == 2.0
    assert _value(SLD=["nzz.ch"], URL=["https://www.nzz.ch/"]) == 0.0


def test_the_three_forum_metrics_agree_on_not_available():
    df = pd.DataFrame({"SLD": ["reddit.com"], "Timestamp": [pd.Timestamp("2026-12-01")], "Source IP": ["10.42.0.21"],
                       "Destination IP": ["8.8.4.4"], "Length": [100]})
    for f in (common._fn_self_harm_forum_visits, common._fn_self_harm_forum_up_bytes, common._fn_self_harm_forum_mean_session_len_sec):
        assert np.isnan(f(df)[0])
