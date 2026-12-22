"""Which kind of website a hostname is: the sites of a day, the fixed lists, and stored answers.

The thesis decides with fixed lists what a website means, so a site nobody wrote into a list is not
recognised (process/AISiteCategories.md). Here every hostname gets one category from
CATEGORIES, decided once and stored (SiteStore), so the same hostname always gives the same result:

1. the fixed lists of the thesis (``list_category``),
2. else public lists built into a local file (site_lists.py; nothing is sent),
3. else the stored answer of a language model (site_classifier.py),
4. else "unknown". Unknown never counts as a visit and never as "no visit".

This module never talks to a model. It only says which hostnames there are (``day_sites``), what may
be sent (``clean_host``) and what is known (``Categories``). Nothing here changes the criteria, the
"in use" count (trackers are part of why that works) or a flag.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

from . import help_sites, orgs
from .jsonfile import UnreadableFile, locked, read_json, write_json

# category -> what it means (also the model's instruction, so a change here is a new prompt version)
CATEGORIES: dict[str, str] = {
    "ads_tracking": "advertising, analytics, tracking, error or usage reporting loaded by other sites and apps",
    "infrastructure": "content delivery and hosting for many customers, an operating system's services, updates, login, "
                      "certificates, DNS (not the content servers of one service)",
    "social": "social networks, forums, messaging and chat",
    "streaming": "video, music, radio, TV, podcasts",
    "games": "games and gaming platforms",
    "shopping": "online shops and marketplaces",
    "food": "ordering or delivery of food",
    "news": "newspapers, magazines and news sites",
    "search": "general search engines",
    "work_study": "work, school and university, office software, email, programming",
    "health": "physical health, fitness, diet, medical information",
    "help": "help for mental health: crisis lines, counselling, therapy, self-help groups, information on mental health",
    "other": "a website that clearly fits none of the others (finance, travel, government, ...)",
}
UNKNOWN = "unknown"
NOT_A_VISIT = frozenset({"ads_tracking", "infrastructure"})   # loaded by other sites, nobody visits them

# A site of a usual kind that also offers something serious gets its usual kind and this flag (team, 01.12.): booking any doctor is "health", and may concern mental health. It is no sign of harm, changes
# no score and no flag of the portal. Only where the site itself offers it: on a network, a search engine or a
# video platform anything may be about anything, so a flag there would say nothing.
MAY_CONCERN = "mental_health"
NO_FLAG = NOT_A_VISIT | {"help", "social", "search", "streaming"}

VISIT_GAP_MIN = 10        # as daily.VISIT_GAP_MIN: a new visit after 10 minutes without traffic
MAX_STARTS = 10           # start times kept per site and day

# ── What may leave the house ─────────────────────────────────────────────────────────────────

_HOST_RE = re.compile(r"^(?=.{4,200}$)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
# One address per customer or person: the first part names the school, company or household.
_TENANT_SUFFIXES = ("sharepoint.com", "onmicrosoft.com", "slack.com", "atlassian.net", "zendesk.com", "okta.com",
                    "auth0.com", "service-now.com", "salesforce.com", "force.com", "zoom.us", "webex.com",
                    "instructure.com", "myworkday.com", "myworkdayjobs.com", "personio.de", "workplace.com")
# Somebody's own machine at home: never sent, not even shortened.
_PERSONAL_SUFFIXES = ("ts.net", "myfritz.net", "duckdns.org", "synology.me", "dyndns.org", "ddns.net", "no-ip.org",
                      "ngrok.io", "ngrok-free.app", "trycloudflare.com")
_HEX = re.compile(r"^[0-9a-f-]{8,}$")
_MIXED = re.compile(r"[a-z][0-9]+[a-z]")       # digits between letters: a1bcdef23ghij


def _under(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def _looks_like_id(label: str) -> bool:
    """A label made by a machine for one user, session or server (a1b2c3d4e5, o4505123, a UUID,
    collector-ab12cd34ef)."""
    digits = sum(c.isdigit() for c in label)
    return (len(label) >= 30 or digits >= 4 or (bool(_HEX.match(label)) and digits >= 1)
            or any(len(t) >= 10 and _MIXED.search(t) for t in label.split("-")))


def clean_host(host: Any) -> str | None:
    """The hostname as it is stored and sent, or None when it must not be.

    Dropped: local names, addresses, service names, personal endpoints, this deployment's own names.
    Shortened: "www.", names of one school or company (tenant.sharepoint.com -> sharepoint.com), and
    everything from a machine-made label on (a1b2c3d4.app.example.com -> app.example.com)."""
    h = orgs.normalise_host(host)
    if h is None or orgs.is_local_name(h) or "." + h in orgs.LOCAL_SUFFIXES or not _HOST_RE.match(h):
        return None
    if any(_under(h, s) for s in _PERSONAL_SUFFIXES) or orgs.organisation(h) in orgs.DEPLOYMENT_ORGS:
        return None
    if any(re.search(p, h) for p in orgs.DEPLOYMENT_HOST_PATTERNS) or h.endswith(".arpa"):
        return None
    for s in _TENANT_SUFFIXES:
        if _under(h, s):
            return s
    registered = orgs.organisation(h)
    first = registered.split(".", 1)[0]
    if first.isdigit() and len(first) > 4:
        return None                                   # 1234567.example is a number, not a site
    labels = h[: -len(registered)].rstrip(".").split(".") if h != registered else []
    for i in range(len(labels) - 1, -1, -1):          # from the domain outwards: cut at the first id
        if _looks_like_id(labels[i]):
            labels = labels[i + 1:]
            break
    if labels and labels[0] == "www":
        labels = labels[1:]
    return ".".join([*labels, registered]) if labels else registered


# ── Fixed lists (thesis) ─────────────────────────────────────────────────────────────────────

HELP_LISTS = ("CRISIS_SLDS", "THERAPY_SLDS", "MENTAL_HEALTH_SLDS")
# On the thesis' therapy and mental-health lists, but not only about that (team, 01.12., after
# the first test): their usual kind, with the flag. The thesis metrics keep their own lists.
CORRECTIONS: dict[str, str] = {d: "health" for d in ("doctolib.de", "doctolib.at", "zocdoc.com", "doktor.ch",
                                                      "healthline.com")}
LIST_CATEGORY: dict[str, str] = {
    **{name: "help" for name in HELP_LISTS},
    "SOCIAL_SLDS": "social", "STREAMING_SLDS": "streaming", "PRODUCTIVITY_SLDS": "work_study",
    "FOOD_DELIVERY_SLDS": "food", "DIET_SLDS": "health", "SMART_SCALE_SLDS": "health",
}


def fixed_lists(common: Any) -> dict[str, str]:
    """Domain -> category from the thesis lists (metrics.common) and the portal's own help sites
    (help_sites.py). Help lists win over the others; the large shared domains (google.com, microsoft.com, ...)
    say nothing about one of their hosts."""
    shared = set(getattr(common, "PRODUCTIVITY_SHARED_HOSTS", {}))
    out: dict[str, str] = {dom: "help" for dom in sorted(help_sites.ALL)}
    for name in sorted(LIST_CATEGORY, key=lambda n: n not in HELP_LISTS):
        for dom in getattr(common, name, ()):
            if dom not in shared and dom not in orgs.INFRA_ORGS:
                out.setdefault(dom, CORRECTIONS.get(dom) or LIST_CATEGORY[name])
    return out


def list_category(host: str, lists: dict[str, str]) -> tuple[str | None, bool]:
    """(category from the fixed lists or None, final). A list names a domain, not its hosts: an ad
    server of a listed network (alb.reddit.com) is not the network. So the list is final for the domain
    itself, and for every host of a help site; for another host of a listed domain it is only a hint
    that a stored answer "ads_tracking" or "infrastructure" overrides."""
    if orgs.counted_organisation(host) is None:
        return "infrastructure", True          # sync, operating system, CDN: the lists of orgs.py
    if host in lists:
        return lists[host], True
    if any(lists.get(d) == "help" for d in _suffixes(host)):
        return "help", True                    # every host of a help site, whatever its domain form (mind.org.uk)
    cat = lists.get(orgs.organisation(host))
    return cat, cat == "help"


# ── Sites of a day ───────────────────────────────────────────────────────────────────────────

def _hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _visits(minutes: np.ndarray) -> dict[str, Any]:
    """Sorted minutes of the day with traffic -> visits (a new one after VISIT_GAP_MIN), minutes and starts. Minutes are
    those with traffic, not from the first to the last: a widget that polls every few minutes would count for hours.
    "spans": [first, last] minute of the first MAX_STARTS visits, so that visits of several help sites can be joined
    with the listed ones (help_visits); never shown."""
    first = [i for i, x in enumerate(minutes) if i == 0 or x - minutes[i - 1] > VISIT_GAP_MIN]
    last = [i - 1 for i in first[1:]] + [len(minutes) - 1]
    return {"visits": len(first), "minutes": int(len(minutes)),
            "starts": [_hhmm(int(minutes[i])) for i in first[:MAX_STARTS]],
            "spans": [[int(minutes[a]), int(minutes[b])] for a, b in list(zip(first, last))[:MAX_STARTS]]}


def day_sites(df_day: pd.DataFrame, day: date, ip_to_device: dict[str, str] | None = None,
              active: dict[str, np.ndarray] | None = None, exclude: Iterable[str] = ()) -> dict[str, Any]:
    """Visits per cleaned hostname on this day: {host: {"visits", "minutes", "starts", "packets"}}.

    With `active` (device name -> its slots in use, daily.active_slots) also "used": the same counts only from slots in
    which the device was in use and without the person's own background hosts (`exclude`, calibration), or None. Apps
    exchange traffic in the background around the clock: without this a messenger has "visits" of hours.

    Traffic only (no DNS lookups), of the person's named devices when there are any. Hosts that are
    infrastructure by the fixed lists are left out. All other hosts are kept, however little traffic they
    had: a short visit next to a video stream counts as much (orgs_top keeps the busiest only)."""
    if df_day.empty or "ResolvedHost" not in df_day.columns:
        return {}
    # on integer codes and masks: a busy day has 8 million packets and the export little memory
    codes, names = pd.factorize(df_day["ResolvedHost"])
    heads = orgs.cname_heads(df_day)
    clean: list[str | None] = []
    for n in names:
        h = orgs.normalise_host(n)
        h = orgs._head(h, heads) if h else None
        clean.append(clean_host(h) if h and orgs.counted_organisation(h) is not None else None)
    usable = np.array([c is not None for c in clean] + [False])      # last: code -1, no hostname
    keep = usable[codes] & ~orgs.is_dns(df_day)
    if ip_to_device:
        near = np.zeros(len(df_day), dtype=bool)
        for col in ("Source IP", "Destination IP"):
            if col in df_day.columns:
                near |= df_day[col].isin(list(ip_to_device)).to_numpy(bool)
        keep &= near
    if not keep.any():
        return {}
    minute = (df_day["Timestamp"].to_numpy()[keep] - np.datetime64(pd.Timestamp(day))) // np.timedelta64(1, "m")
    minute = np.clip(minute.astype(np.int64), 0, 24 * 60 - 1)
    used = np.zeros(int(keep.sum()), dtype=bool)
    for dev, slots in (active or {}).items():
        ips = [ip for ip, name in (ip_to_device or {}).items() if name == dev] or [dev]
        mine = np.zeros(len(df_day), dtype=bool)
        for col in ("Source IP", "Destination IP"):
            if col in df_day.columns:
                mine |= df_day[col].isin(ips).to_numpy(bool)
        used |= mine[keep] & np.asarray(slots, dtype=bool)[minute * len(slots) // (24 * 60)]
    if active is not None and exclude:
        own = orgs._exclusions(exclude)
        background = np.array([(orgs._head(h, heads) if (h := orgs.normalise_host(n)) else None) in own for n in names] + [False])
        used &= ~background[codes[keep]]
    host_of = np.array([c or "" for c in clean], dtype=object)
    f = pd.DataFrame({"code": codes[keep], "minute": minute, "used": used})
    per_min = f.groupby(["code", "minute"])["used"].agg(["size", "any"]).reset_index()
    per_min["host"] = host_of[per_min["code"].to_numpy()]             # two names can clean to one host
    per_min = per_min.groupby(["host", "minute"], sort=True).agg(n=("size", "sum"), used=("any", "any")).reset_index()
    out: dict[str, Any] = {}
    for host, g in per_min.groupby("host", sort=True):
        m = g["minute"].to_numpy()
        out[str(host)] = {**_visits(m), "packets": int(g["n"].sum())}
        if active is not None:
            u = m[g["used"].to_numpy(bool)]
            out[str(host)]["used"] = _visits(u) if len(u) else None
    return out


# ── Site kinds in the criteria (variant, 05.12.) ─────────────────────────────────────────────

# With CMN_CRITERIA_SITE_KINDS=1 the export gives the thesis metrics the kind of each row's website, as the column
# metrics.common.SITE_KIND_COL: a site of kind "social" counts as a social network for F1_DistinctSocial (C1) and
# F2_MeanSocialDurSec, next to the thesis list; chat and productivity stay on the thesis lists (evaluated 05.12.,
# process/AISiteCategories.md). A day is computed again when one
# of its sites gets another of these kinds (kinds_of), e.g. after the hourly classifier answered. Off by default:
# profiles/thesis-alignment.md "Site kinds in the criteria" has the evaluation on the scripted personas.
SITE_KIND_COL = "SiteKind"                    # as metrics.common.SITE_KIND_COL
CRITERIA_KINDS = ("social",)


def criteria_kinds_on() -> bool:
    return os.environ.get("CMN_CRITERIA_SITE_KINDS", "") in ("1", "true", "yes")


def _clean_names(df_day: pd.DataFrame) -> tuple[np.ndarray, list[str | None]]:
    """Codes per row and the cleaned hostname per code, as day_sites cleans them (None: no site)."""
    codes, names = pd.factorize(df_day["ResolvedHost"])
    heads = orgs.cname_heads(df_day)
    clean: list[str | None] = []
    for n in names:
        h = orgs.normalise_host(n)
        h = orgs._head(h, heads) if h else None
        clean.append(clean_host(h) if h and orgs.counted_organisation(h) is not None else None)
    return codes, clean


def site_kinds(df_day: pd.DataFrame, cats: "Categories") -> pd.Series:
    """Per row the kind of its website when it is one of CRITERIA_KINDS, else None (also DNS rows: a lookup is no
    visit)."""
    if df_day.empty or "ResolvedHost" not in df_day.columns:
        return pd.Series([None] * len(df_day), index=df_day.index, dtype=object)
    codes, clean = _clean_names(df_day)
    kind = [k if c and (k := cats.of(c)) in CRITERIA_KINDS else None for c in clean]
    out = np.array(kind + [None], dtype=object)[codes]
    out[orgs.is_dns(df_day)] = None
    return pd.Series(out, index=df_day.index, dtype=object)


def kinds_of(hosts: Iterable[str], cats: "Categories") -> dict[str, str]:
    """{host: kind} of the hosts with one of CRITERIA_KINDS: stored with a day record, so the export sees when a
    site of that day got another kind."""
    return {h: k for h in sorted(hosts) if (k := cats.of(h)) in CRITERIA_KINDS}


# ── Stored answers ───────────────────────────────────────────────────────────────────────────

class SiteStore:
    """<home>/site_categories.json: hostname -> answer. It shows which sites people visited, so it
    stays on this machine, readable by its owner only, and is never in git."""

    FILE = "site_categories.json"

    def __init__(self, home: Path):
        self.path = Path(home) / self.FILE

    def load(self) -> dict[str, dict[str, Any]]:
        """Raises ValueError for an unreadable file: overwriting it would lose every answer."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        data = json.loads(text)
        if not isinstance(data, dict) or not isinstance(data.get("hosts"), dict):
            raise ValueError(f"{self.path}: no hosts")
        return data["hosts"]

    def add(self, answers: dict[str, dict[str, Any]], replace: bool = False) -> int:
        """Store answers; an existing one is kept (results stay reproducible) unless `replace`. Load, change and save
        under the file's lock (jsonfile.py)."""
        with locked(self.path):
            hosts = self.load()
            new = {h: a for h, a in answers.items() if replace or h not in hosts}
            if new:
                hosts.update(new)
                write_json(self.path, {"hosts": hosts}, sort_keys=True)
        return len(new)


def crisis_listed(host: str, crisis: frozenset[str]) -> bool:
    """The host, or a domain it lies under, is on a fixed crisis list (help_groups()["crisis"]: the thesis's
    CRISIS_SLDS and help_sites.py). Such a site cannot be marked as not relevant: one global mark would silence the
    crisis flag and the crisis emails for every person (review of PR 65)."""
    return bool({host, *_suffixes(host)} & crisis)


class NotRelevantStore:
    """<home>/site_not_relevant.json: sites a clinician marked as "not relevant" (no crisis or help site, e.g. a
    sleep-help page the lists or the model counted as help; expert call 03.12.), for everyone: host -> {by, at}. A
    marked host and every host under it count in no help group and as no help site. Like the stored answers it
    shows which sites people visited: owner-only, never in git. site_not_relevant.last-good.json next to it is a
    copy of the last marks read without error (not_relevant() uses it while the file cannot be read)."""

    FILE = "site_not_relevant.json"
    COPY = "site_not_relevant.last-good.json"

    def __init__(self, home: Path):
        self.path = Path(home) / self.FILE
        self.copy_path = Path(home) / self.COPY

    def load(self) -> dict[str, dict[str, Any]]:
        """host -> {by, at}; {} while the file does not exist, and for a file with just {} (what someone writes by
        hand to clear every mark). A file that exists but cannot be read raises UnreadableFile, so add() and remove()
        cannot write one mark over all the others."""
        hosts = read_json(self.path, missing={}).get("hosts", {})
        if not isinstance(hosts, dict):
            raise UnreadableFile(self.path, '"hosts" is not an object')
        return hosts

    def last_good(self) -> dict[str, dict[str, Any]] | None:
        """The marks in the copy (keep_last_good); None if there is none or it cannot be read either."""
        try:
            hosts = read_json(self.copy_path, missing={}).get("hosts")
        except UnreadableFile:
            return None
        return hosts if isinstance(hosts, dict) else None

    def keep_last_good(self, hosts: dict[str, dict[str, Any]]) -> None:
        """Keep `hosts`, just read or written without error, as the copy. Only when it differs, so reading
        writes nothing while the marks stay the same. A copy that cannot be written is logged, never raised."""
        if self.last_good() == hosts:
            return
        try:
            self._write(self.copy_path, hosts)
        except OSError as e:
            logging.getLogger(__name__).warning("%s not written (%s)", self.copy_path, e)

    def _write(self, path: Path, hosts: dict[str, dict[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"hosts": hosts}, f, indent=1, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def _save(self, hosts: dict[str, dict[str, Any]]) -> None:
        self._write(self.path, hosts)
        self.keep_last_good(hosts)

    def add(self, host: str, by: str, crisis: frozenset[str] = frozenset()) -> dict[str, dict[str, Any]]:
        """Mark the cleaned host (its domain and every host under it). `crisis`: the fixed crisis list, whose
        sites cannot be marked."""
        clean = clean_host(host)
        if not clean:
            raise ValueError(f"not a hostname: {host!r}")
        if crisis_listed(clean, crisis):
            raise ValueError(f"{clean} is on the fixed crisis list and cannot be marked as not relevant")
        if orgs.is_public_suffix(clean):              # a mark covers every host under it (review of PR 65)
            raise ValueError(f"{clean} is a public suffix, not a site: it cannot be marked as not relevant")
        with locked(self.path):           # load, change, save as one step: two marks at once both stay
            hosts = self.load()
            hosts[clean] = {"by": by, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            self._save(hosts)
        return hosts

    def remove(self, host: str) -> dict[str, dict[str, Any]]:
        key = clean_host(host) or host    # stored cleaned, as add() does
        with locked(self.path):
            hosts = self.load()
            if hosts.pop(key, None) is not None:
                self._save(hosts)
        return hosts


_MARKED: dict[str, tuple[float, frozenset[str]]] = {}


def not_relevant(home: Path | None) -> frozenset[str]:
    """The hosts marked as not relevant (NotRelevantStore), read again when the file changes."""
    if home is None:
        return frozenset()
    path = Path(home) / NotRelevantStore.FILE
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return frozenset()
    hit = _MARKED.get(str(path))
    if hit is None or hit[0] != mtime:
        store = NotRelevantStore(home)
        try:
            marks = store.load()
        except UnreadableFile as e:
            # Read on every page, for everybody, and by the notify run: a broken file must not take them down.
            # It uses the last marks read without error: with none, a dismissed crisis or self-harm site would
            # count again and the notify run would mail the clinicians about it at once (review of PR 91).
            # Marking, unmarking and the list in Settings answer with the error (NotRelevantStore.load).
            copy = store.last_good()
            if copy is None:
                logging.getLogger(__name__).warning(
                    "%s There is no %s either: the sites marked as not relevant count again until then.", e, store.COPY)
                marks = {}
            else:
                logging.getLogger(__name__).warning("%s Until then the marks in %s are used.", e, store.COPY)
                marks = copy
        else:
            store.keep_last_good(marks)
        # a public suffix that got into the file anyway would cover every site under it: never a mark
        hit = (mtime, frozenset(h for h in marks if not orgs.is_public_suffix(h)))
        _MARKED[str(path)] = hit
    return hit[1]


def is_marked(host: str, marked: frozenset[str]) -> bool:
    """The host, or a domain it lies under, was marked as not relevant."""
    return bool(marked) and bool({host, *_suffixes(host)} & marked)


class Categories:
    """Category of a (cleaned) hostname: fixed lists, public lists, then stored answers, then unknown. A host marked
    as not relevant (NotRelevantStore) is "other": no help site, also not for the assistant."""

    def __init__(self, lists: dict[str, str], stored: dict[str, dict[str, Any]] | None = None, lookup: Any = None,
                 marked: frozenset[str] = frozenset(), crisis: frozenset[str] = frozenset()):
        self.lists = lists
        self.stored = stored or {}
        self.lookup = lookup                  # site_lists.Lookup, or None
        self.marked = marked
        self.crisis = crisis                  # the fixed crisis list: a mark never applies to it

    def listed(self, host: str) -> tuple[str | None, bool, bool]:
        """(category, final, flag) from the fixed lists, else from the public ones."""
        cat, final = list_category(host, self.lists)
        if cat is not None or self.lookup is None:
            return cat, final, False
        found = self.lookup.of(host)
        return (None, False, False) if found is None else (found[0], found[2], found[1])

    @classmethod
    def load(cls, home: Path, common: Any) -> "Categories":
        try:
            stored = SiteStore(home).load()
        except (OSError, ValueError):
            stored = {}                       # the portal still works, with the fixed lists only
        from . import site_lists
        return cls(fixed_lists(common), stored, site_lists.Lookup(Path(home) / site_lists.FILE), not_relevant(home),
                   help_groups(common)["crisis"])

    def info(self, host: str) -> dict[str, Any]:
        """{"category", "also" (a second kind or None), "service" (whose content server it is, or None),
        "may_concern" (MAY_CONCERN or None)}."""
        cat = self.of(host)
        out = {"category": cat, "also": None, "service": None, "may_concern": None}
        if CORRECTIONS.get(orgs.organisation(host)) == cat:
            return {**out, "may_concern": MAY_CONCERN}
        listed, final, flag = self.listed(host)
        answer = self.stored.get(host) or {}
        if final or cat == UNKNOWN or answer.get("category") != cat:
            if flag and listed == cat and cat not in NO_FLAG:
                out["may_concern"] = MAY_CONCERN
            return out                        # the list decided (or nothing is known)
        if answer.get("also") in CATEGORIES:
            out["also"] = answer["also"]
        # shown instead of the host, so never a site of another kind and never a help site: a wrong answer
        # must not say that somebody visited one
        service = answer.get("service")
        if cat not in NOT_A_VISIT | {"help"} and isinstance(service, str) and self.of(service) in (cat, UNKNOWN):
            out["service"] = service
        if answer.get("may_concern") == MAY_CONCERN and cat not in NO_FLAG:
            out["may_concern"] = MAY_CONCERN
        return out

    def of(self, host: str) -> str:
        if is_marked(host, self.marked) and not crisis_listed(host, self.crisis):
            return "other"
        cat, final, _ = self.listed(host)
        if final and cat:
            return cat
        answer = (self.stored.get(host) or {}).get("category")
        if answer not in CATEGORIES:          # not asked yet, or the model could not tell
            return cat if cat == "other" and answer == UNKNOWN else UNKNOWN
        if cat and cat != "other" and answer not in NOT_A_VISIT:
            return cat                        # a listed domain: the model may only say "not a visit"
        return answer

    def needs_answer(self, host: str) -> bool:
        return not self.listed(host)[1] and host not in self.stored

    def pending(self, hosts: Iterable[str]) -> list[str]:
        return sorted({h for h in hosts if self.needs_answer(h)})


def by_category(sites: dict[str, Any] | None, cats: Categories) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    """The day's sites per category, most visits first; "unknown" included, not-a-visit left out. The
    content servers of one service are shown under the service (ytimg.com as youtube.com): the same visit
    reaches several of them, so the largest count is taken, not the sum. Each site carries "also" and
    "may_concern".

    Where the record knows the use ("used"), only visits within it count, except for help and flagged sites: reading one
    such site reaches too few organisations to count as use, and no app polls them in the background."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for host, v in (sites or {}).items():
        i = cats.info(host)
        if i["category"] in NOT_A_VISIT:
            continue
        if "used" in v and i["category"] != "help" and not i["may_concern"]:
            v = v["used"]
            if not v:
                continue                      # only in the background
        name = i["service"] or host
        m = merged.setdefault((i["category"], name), {"visits": 0, "minutes": 0, "starts": [], "also": None,
                                                        "may_concern": None})
        if v.get("visits", 0) > m["visits"]:
            m["visits"], m["starts"] = v["visits"], list(v.get("starts") or [])
        m["minutes"] = max(m["minutes"], v.get("minutes", 0))
        m["also"], m["may_concern"] = m["also"] or i["also"], m["may_concern"] or i["may_concern"]
    out: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for (c, name), m in merged.items():
        out.setdefault(c, []).append((name, m))
    for c in out:
        out[c].sort(key=lambda x: (-x[1].get("visits", 0), -x[1].get("minutes", 0), x[0]))
    return out


def _complete_spans(v: dict[str, Any] | None) -> list[list[int]] | None:
    """The visits of a site as [first, last] minutes, or None when the record does not hold all of them (older records,
    or more than MAX_STARTS visits)."""
    spans = (v or {}).get("spans")
    return spans if isinstance(spans, list) and len(spans) == v.get("visits") else None


# The site groups of daily.site_visits and the thesis lists they come from.
HELP_GROUPS = {"crisis": "CRISIS_SLDS", "therapy": "THERAPY_SLDS", "mental_health": "MENTAL_HEALTH_SLDS"}


def help_groups(common: Any, professional: bool = True) -> dict[str, frozenset[str]]:
    """Help domains per site group: the thesis lists and help_sites.py, without the sites for any doctor or
    illness (CORRECTIONS), and for parents (`professional` False) without help_sites.PROFESSIONALS_ONLY."""
    hidden = frozenset() if professional else help_sites.PROFESSIONALS_ONLY
    return {g: (frozenset(getattr(common, name, ())) | help_sites.HELP_SITES[g]) - set(CORRECTIONS) - hidden
            for g, name in HELP_GROUPS.items()}


def _suffixes(host: str) -> list[str]:
    """www.mind.org.uk -> [mind.org.uk, org.uk]: the domains a host lies under (not the top-level one)."""
    parts = host.split(".")
    return [".".join(parts[i:]) for i in range(1, len(parts) - 1)]


def _groups_of(h: str, groups: dict[str, frozenset[str]], cats: Categories | None,
               marked: frozenset[str]) -> list[str]:
    """The help groups a host of the day counts in (see group_visits)."""
    under = {h, *_suffixes(h)}
    if is_marked(h, marked) and not under & groups["crisis"]:     # a crisis-list site always counts
        return []
    in_groups = [g for g in HELP_GROUPS if under & groups[g]]
    if not in_groups and cats is not None and list_category(h, cats.lists)[0] != "help" \
            and cats.info(h)["category"] == "help":
        return ["mental_health"]
    return in_groups


def group_hosts(sites: dict[str, Any] | None, groups: dict[str, frozenset[str]], cats: Categories | None = None,
                marked: frozenset[str] = frozenset()) -> dict[str, dict[str, int]]:
    """Per help group, the day's hosts in it and their visits (as group_visits counts the group)."""
    out: dict[str, dict[str, int]] = {}
    for h, v in (sites or {}).items():
        for g in _groups_of(h, groups, cats, marked):
            out.setdefault(g, {})[h] = int((v or {}).get("visits") or 0)
    return out


def group_visits(sites: dict[str, Any] | None, groups: dict[str, frozenset[str]],
                 cats: Categories | None = None, marked: frozenset[str] = frozenset()) -> dict[str, dict[str, Any]]:
    """The day's visits per site group, counted from the sites of the day record (day_sites), in place of the
    export's daily.site_visits: sites in `groups` (help_groups), matched by the host or any domain it lies under,
    and with `cats` (professionals) also the help sites on no list (stored answers, public lists) under
    "mental_health". Groups without a visit are left out.

    Not the export's counts, because those match the thesis lists as they are: the domain of the resolved host (a
    site served through a CNAME has the CDN's, mind.org.uk becomes org.uk), the doctor sites of CORRECTIONS, and the
    sites parents must not see (147.ch). Read when a page is shown: a change to help_sites.py needs no recomputing."""
    found: dict[str, list[dict[str, Any]]] = {}
    for h, v in (sites or {}).items():
        for g in _groups_of(h, groups, cats, marked):       # a host marked as not relevant counts in none
            found.setdefault(g, []).append(v)
    return {g: join_visits(vs) for g, vs in found.items()}


def model_help_hits(day_sites: Iterable[tuple[str, dict[str, Any] | None]], groups: dict[str, frozenset[str]],
                    cats: Categories, marked: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    """The sites that count as help only because the model or a public list says so (no fixed help list), over the
    given days of any number of people: [{host, mark, source, visits, dates, last_day}], most visits first. `dates`
    counts calendar dates: two people on the same day are one date (no person is counted or named). For the
    clinicians' review in Settings (PR 65: correct the classifier's recall in one place). `day_sites`:
    (ISO date, the day record's sites)."""
    found: dict[str, dict[str, Any]] = {}
    for day, day_s in day_sites:
        for h, v in (day_s or {}).items():
            under = {h, *_suffixes(h)}
            if is_marked(h, marked) or any(under & groups[g] for g in HELP_GROUPS):
                continue                                 # marked already, or on a fixed help list
            if list_category(h, cats.lists)[0] == "help" or cats.info(h)["category"] != "help":
                continue
            hit = found.setdefault(h, {"host": h, "mark": clean_host(h) or h,
                                       "source": "public list" if cats.listed(h)[0] == "help" else "model",
                                       "visits": 0, "dates": set(), "last_day": day})
            hit["visits"] += int((v or {}).get("visits") or 0)
            hit["dates"].add(day)
            hit["last_day"] = max(hit["last_day"], day)
    out = [{**h, "dates": len(h["dates"])} for h in found.values()]
    return sorted(out, key=lambda h: (-h["visits"], h["host"]))


def help_visits(sites: dict[str, Any] | None, cats: Categories,
                listed: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Visits to help sites that no fixed list has, joined with `listed` (daily.site_visits of the listed
    mental-health sites, which counts those already), or None when there are no such sites (join_visits)."""
    found = [v for h, v in (sites or {}).items()
             if list_category(h, cats.lists)[0] != "help" and cats.info(h)["category"] == "help"]
    return join_visits(found, listed) if found else None


def join_visits(found: list[dict[str, Any]], listed: dict[str, Any] | None = None) -> dict[str, Any]:
    """Visits of several sites joined with `listed` (a group of daily.site_visits), counted as daily.site_visits
    counts: a visit ends after VISIT_GAP_MIN minutes without traffic to any of these sites (reading two help sites at
    once is one visit), and lasts from its first to its last minute (at least 1). Where a record does not hold the
    times of every visit, that site's visits and minutes are added as they are."""
    spans: list[list[int]] = []
    visits = minutes = 0
    starts: set[str] = set()
    for v in [*found, *([listed] if listed else [])]:
        s = _complete_spans(v)
        if s is None:
            visits, minutes = visits + int(v.get("visits") or 0), minutes + int(v.get("minutes") or 0)
            starts.update(v.get("starts") or [])
        else:
            spans += s
    joined: list[list[int]] = []
    for a, b in sorted(spans):
        if joined and a - joined[-1][1] <= VISIT_GAP_MIN:
            joined[-1][1] = max(joined[-1][1], b)
        else:
            joined.append([a, b])
    return {"visits": visits + len(joined), "minutes": minutes + sum(max(1, b - a) for a, b in joined),
            "starts": sorted(starts | {_hhmm(a) for a, _ in joined})}
