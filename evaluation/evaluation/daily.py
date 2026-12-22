"""Daily metrics per dataset, computed exactly like the app's Early Signs page (`compute_all_daily` in
`app_pcap_to_dsm5/app/pages/01_Early_Signs_Overview.py`), but one day at a time and without Streamlit's cache.

The page keeps every loaded day in `st.cache_data` (up to 256 entries), so four weeks of three personas need
more than 20 GB. Here a day is loaded, computed and released before the next one, which keeps memory at the size
of one day. The metric code itself is the app's (`metrics/`), imported unchanged.

Per dataset and day the result is the page's `today` row: the base record (`compute_daily_base_record`) plus every
criterion metric under its `dist_col`, with the days before it as history (`ALL_DAILY`), as on the page.
"""

from __future__ import annotations

import ipaddress
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

APP_DIR = Path(__file__).resolve().parents[2] / "app_pcap_to_dsm5" / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from metrics.base_features import compute_daily_base_record  # noqa: E402
from metrics.common import NIGHT_FROM_HOUR, drop_background, enrich_with_hostnames, prev_evening  # noqa: E402
from metrics.criterion1 import Criterion1  # noqa: E402
from metrics.criterion2 import Criterion2  # noqa: E402
from metrics.criterion3 import Criterion3  # noqa: E402
from metrics.criterion4 import Criterion4  # noqa: E402
from metrics.criterion5 import Criterion5  # noqa: E402
from metrics.criterion6 import Criterion6  # noqa: E402
from metrics.criterion7 import Criterion7  # noqa: E402
from metrics.criterion8 import Criterion8  # noqa: E402
from metrics.criterion9 import Criterion9  # noqa: E402

# Same classes and order as CRITERION_CLASSES on the page.
CRITERIA = (Criterion1, Criterion2, Criterion3, Criterion4, Criterion5, Criterion6, Criterion7, Criterion8,
            Criterion9)
_PARTITION_RE = re.compile(r"__(\d{8})_(\d{4})\.parquet$")
AUX_KEYS = {"IS_val": "IS", "IV_val": "IV", "nd_ratio": "ND_Ratio", "n_total_packets_today": "n_total_packets_today",
            "n_night_packets_today": "n_night_packets_today", "night_pkts_today": "night_pkts_today",
            "day_pkts_today": "day_pkts_today", "down_bytes_today": "down_bytes_today",
            "up_bytes_today": "up_bytes_today"}


PEER_NETWORK = "10.43.0.0/24"   # peer stack on the gateway (Jitsi, game server): br-peer, HardwareSetup §16


def peer_external(networks: tuple[str, ...] = (PEER_NETWORK,)) -> None:
    """Variant: count the given private networks as public, in this process only.

    The app counts a packet as upload/download only between a private and a public address (`is_outbound`,
    `is_inbound` in metrics/common.py, both built on `is_private_ip`). The runner's calls and games go to the
    peer on the gateway (10.43.0.x, private), so the app ignores them in every up/down metric. With real
    Zoom/Discord servers they would count. This swaps `is_private_ip` in every metrics module that holds it;
    is_outbound/is_inbound use the module's global and follow. The app's files are not changed."""
    import metrics.common as common
    nets = [ipaddress.ip_network(n) for n in networks]
    original = common.is_private_ip

    def is_private_ip(ip_str: str) -> bool:
        try:
            ip = ipaddress.ip_address(ip_str)
        except Exception:
            return False
        if any(ip in n for n in nets):
            return False
        return ip.is_private

    for name, mod in list(sys.modules.items()):
        if (name == "metrics" or name.startswith("metrics.")) and getattr(mod, "is_private_ip", None) is original:
            mod.is_private_ip = is_private_ip


def partitions_by_day(dataset_dir: Path) -> dict[date, list[Path]]:
    """Partition files grouped by the (naive local) day of their start, as `load_day_dataframe` selects them."""
    out: dict[date, list[Path]] = {}
    for p in sorted(Path(dataset_dir).glob("*.parquet")):
        m = _PARTITION_RE.search(p.name)
        if m:
            start = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M")
            out.setdefault(start.date(), []).append(p)
    return out


_SITE_KINDS: dict = {}     # "cats": sites.Categories when the site-kinds variant is on (site_kinds)


def site_kinds(home: Path) -> None:
    """Variant: give the criteria the portal's site classification (frontend/backend/cmn_frontend/sites.py), in this
    process only. `home` holds what is known about hostnames: site_lists.sqlite (the public lists, built locally) and,
    if there is one, site_categories.json (stored answers of a model). Each day's rows then get the column
    metrics.common.SITE_KIND_COL, so a site of kind "social" counts as a network in F1_DistinctSocial and
    F2_MeanSocialDurSec, next to the thesis list; chat and productivity stay on the thesis lists. The app's files are
    not changed."""
    backend = Path(__file__).resolve().parents[2] / "frontend" / "backend"
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))
    import metrics.common as common
    from cmn_frontend import sites
    _SITE_KINDS["cats"] = sites.Categories.load(Path(home), common)
    _SITE_KINDS["sites"] = sites


def load_day(files: list[Path], day: date) -> pd.DataFrame:
    """The page's `_load_day_dataframe_cached`: read, derive Timestamp, keep the day, add hostnames, drop background."""
    frames = []
    for fp in files:
        df = pd.read_parquet(fp)
        if "Timestamp" not in df.columns and {"Date", "Hour"}.issubset(df.columns):
            df["Timestamp"] = pd.to_datetime(df["Date"].astype(str)) + pd.to_timedelta(df["Hour"], unit="h")
        df["Timestamp"] = pd.to_datetime(df["Timestamp"], errors="coerce")
        frames.append(df)
    if not frames:
        return pd.DataFrame(columns=["Timestamp"])
    out = pd.concat(frames, ignore_index=True)
    lo = pd.Timestamp(day)
    out = out[(out["Timestamp"] >= lo) & (out["Timestamp"] < lo + pd.Timedelta(days=1))].copy()
    out["Date"] = out["Timestamp"].dt.date
    out["Hour"] = out["Timestamp"].dt.hour
    out = drop_background(enrich_with_hostnames(out))
    out = out.dropna(subset=["Timestamp"]).sort_values("Timestamp")
    if "cats" in _SITE_KINDS:
        out[_SITE_KINDS["sites"].SITE_KIND_COL] = _SITE_KINDS["sites"].site_kinds(out, _SITE_KINDS["cats"])
    return out


def _log(msg: str) -> None:
    print(msg, flush=True)


def compute_dataset(dataset_dir: Path, days: list[date] | None = None, log=_log) -> tuple[pd.DataFrame, dict]:
    """All days of one dataset (or `days`), in order, each with the previous days as history.

    Returns the daily table and per-criterion error counts. The page silently skips a criterion that raises;
    here it is skipped the same way, but counted."""
    by_day = partitions_by_day(dataset_dir)
    wanted = sorted(set(days) & set(by_day)) if days else sorted(by_day)
    criteria = [cls() for cls in CRITERIA]
    rows: list[dict] = []
    errors: dict[str, int] = {}
    for d in wanted:
        t0 = time.time()
        df_day = load_day(by_day[d], d)
        if df_day.empty:
            continue
        today = compute_daily_base_record(df_day)
        today["Date"] = pd.Timestamp(d)
        history = pd.DataFrame(rows).sort_values("Date") if rows else pd.DataFrame(columns=["Date"])
        # the night window of sleep onset and wake (C4) starts at 22:00 the day before
        prev = [p for p in by_day.get(d - timedelta(days=1), [])
                if int(_PARTITION_RE.search(p.name).group(2)[:2]) >= NIGHT_FROM_HOUR]
        aux_ctx = {"today_row": today, "ALL_DAILY": history,
                   "prev_evening": prev_evening(load_day(prev, d - timedelta(days=1))) if prev else None}
        aux_ctx.update({k: today.get(v) for k, v in AUX_KEYS.items()})
        for crit in criteria:
            try:
                metrics = crit.compute(df_day, today, aux_ctx, history)
            except Exception as e:  # same as the page: skip this criterion for the day
                name = type(crit).__name__
                errors[name] = errors.get(name, 0) + 1
                log(f"  {d} {name}: {type(e).__name__}: {e}")
                continue
            for m in metrics or ():
                if m.get("dist_col"):
                    today[m["dist_col"]] = m.get("value")
        rows.append(today)
        log(f"  {d}: {len(df_day):>9,} rows, {time.time() - t0:5.1f} s ({len(rows)}/{len(wanted)})")
        del df_day
    table = pd.DataFrame(rows).sort_values("Date") if rows else pd.DataFrame(columns=["Date"])
    return table, errors


def phases(plan_csv: Path) -> pd.DataFrame:
    """day -> phase and profile, from a scheduler plan (one row per day)."""
    plan = pd.read_csv(plan_csv, usecols=["day", "phase", "profile"])
    plan = plan.drop_duplicates("day")
    plan["Date"] = pd.to_datetime(plan["day"])
    return plan[["Date", "phase", "profile"]]


def run(parquet_dir: Path, datasets: list[str], out_dir: Path, plans_dir: Path | None = None,
        days: list[date] | None = None) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = {}
    for ds in datasets:
        print(f"{ds}:", flush=True)
        table, errors = compute_dataset(parquet_dir / ds, days)
        if plans_dir is not None and (plans_dir / f"{ds}.csv").exists() and not table.empty:
            table = table.merge(phases(plans_dir / f"{ds}.csv"), on="Date", how="left")
        table.insert(0, "dataset", ds)
        path = out_dir / f"{ds}.daily.csv"
        table.to_csv(path, index=False)
        written[ds] = path
        print(f"  -> {path} ({len(table)} days)" + (f", criterion errors: {errors}" if errors else ""))
    return written


def parse_day(text: str) -> date:
    return datetime.strptime(text, "%Y-%m-%d").date()


def day_range(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]
