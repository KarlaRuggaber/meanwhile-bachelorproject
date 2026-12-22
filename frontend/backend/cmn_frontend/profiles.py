"""Person profiles: who is monitored, from which traffic source, and which devices are theirs.

A *source* is any folder of Parquet captures in processed_parquet/ (a scripted gateway run or live
home traffic). A *profile* is a person: a name, a source, and either all devices of the source or a
set of device IPs. With a device set, the metrics are computed on that person's traffic only, so
several people behind one router are kept apart. Scripted sources may also have a plan (ground
truth, baseline and clinical phase) and expectations; live sources use the profile's own baseline
period instead.

Stored in <home>/profiles.json. If the file does not exist yet, one profile per scripted persona is
created (all devices of its source, so its numbers stay those of the evaluation).

A new person gets a random pseudonymous id (`p` and five characters, e.g. p7k3m2) and no source yet: the
profile waits for the phone's first data. When the dataset gw_<id>_a shows up, fill_in_sources() makes it the
profile's source, with the phone from devices.real.csv (process/Registration.md, 3.1 and 3.2). The study team
can add a profile with a chosen id on the command line:

    python -m cmn_frontend.profiles add --id <id> --name <name> [--source <source>]
    python -m cmn_frontend.profiles fill-in      # what the portal and the notify run do by themselves

The clinicians assigned to a person manage the person's logins (process/Registration.md 3.9). The study team changes
them on the command line, for example when a clinician leaves (the portal lets an assigned clinician add another one
and take themselves off, and any clinician take on a person without one):

    python -m cmn_frontend.profiles assign <id> <username>
    python -m cmn_frontend.profiles unassign <id> <username>
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import logging
import re
import secrets
import sys
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from .groundtruth import load_devices
from .jsonfile import UnreadableFile, locked, read_json, write_json
from .partitions import list_datasets
from .personas import PERSONAS
from .settings import Settings

log = logging.getLogger(__name__)
_WARNED: set[tuple[str, tuple[str, ...]]] = set()     # (profile, unmatched entries) already warned about
_FILL_WARNED: set[tuple[str, ...]] = set()    # fill-in problems already logged (it runs on every page load)

REFERENCE_MODES = ("none", "baseline", "all")
IN_USE_RULES = ("packets", "orgs")
_HOST_RE = re.compile(r"^[a-z0-9_]([a-z0-9_.-]{0,252})$")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")   # every id, the existing ones (ben, maria, ...) included
# A new id also fits the gateway's names (dataset gw_<id>_a, device <id>_phone_vpn): no "-", which add-phone.sh
# refuses. Checked when a profile is created, not on later saves, so the existing ids stay as they are.
NEW_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,39}$")
# Random ids: "p" and five of these characters (no 0, o, 1, l, i: they can be read out loud), about 28 million.
ID_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
ID_LENGTH = 5


@dataclass
class Device:
    ip: str
    label: str = ""


def random_id() -> str:
    """A pseudonymous id like p7k3m2, never made from the name."""
    return "p" + "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))


def check_new_id(pid: str) -> None:
    if not NEW_ID_RE.match(pid or ""):
        raise ValueError("id: lowercase letters, digits and _ (no -), starting with a letter or digit, "
                         "at most 40 characters")


def vpn_dataset(pid: str) -> str:
    """The dataset of a person's phone in the study VPN (gateway-vpn/add-phone.sh): gw_<id>_a."""
    return f"gw_{pid}_a"


@dataclass
class Profile:
    id: str
    name: str
    source: str                          # "" while the person waits for their first data
    all_devices: bool = True
    devices: list[Device] = field(default_factory=list)
    baseline_first: str | None = None    # YYYY-MM-DD; used when the source has no plan
    baseline_last: str | None = None
    persona: str | None = None           # key of the scripted persona (expectations), if any
    reference: str | None = None         # reference group: "none" | "baseline" | "all" (None: default)
    # How "in use" is counted (observed.py, orgs.py); None: packets for scripted personas, else the
    # CMN_ACTIVE_ORGS default. Keys: rule ("packets" | "orgs"), cutoff (organisations per 5 min),
    # exclude (the person's own background hosts), hostless (packets without a hostname per 5 min
    # that also count, for calls and games; 0: off), device_cutoffs (device name or IP -> its own
    # cutoff, e.g. a laptop left on at night), night_isolated_devices (device names or IPs whose lone
    # slots between 00:00 and 06:00 do not count: open tabs refreshing on a laptop that did not sleep,
    # process/LaptopNightRule.md), criteria_filter (bool), timing_from_use (bool, default
    # on with the organisation rule and a cutoff: the criteria's timing features from the in-use
    # slots, daily.TIMING_FEATURES), calibration (report).
    in_use: dict[str, Any] | None = None
    # process/Registration.md 3.9: who added the person (a username; None for the study team and the profiles from
    # before) and the clinicians assigned to them (usernames with `professional`). Set when the person is added.
    created_by: str | None = None
    clinicians: list[str] = field(default_factory=list)

    @property
    def waiting(self) -> bool:
        """No source yet: added in the portal, the phone's first data has not arrived (fill_in_sources)."""
        return not self.source

    @property
    def reference_mode(self) -> str:
        """Which of this person's days count as typical (reference group) for the others.

        Default: a scripted persona's baseline days (they live an everyday profile without symptoms
        from profiles/tier0-healthy before the clinical phase); nobody else's. A persona only counts
        for the other personas, a real person only for other real people (api.in_reference_group).
        """
        if self.reference in REFERENCE_MODES:
            return self.reference
        return "baseline" if self.persona else "none"

    @property
    def device_ips(self) -> list[str]:
        return sorted({d.ip for d in self.devices})

    @property
    def view_key(self) -> str:
        """Cache key of the traffic this profile is computed on."""
        if self.all_devices or not self.devices:
            return "all"
        return "dev-" + hashlib.md5(",".join(self.device_ips).encode()).hexdigest()[:10]

    @property
    def cache_name(self) -> str:
        """Folder of this profile's day records inside the cache directory; "" without a source (no records)."""
        if not self.source:
            return ""
        return self.source if self.view_key == "all" else f"{self.source}/@{self.view_key}"

    def shares_devices(self, other: "Profile") -> bool:
        """Whether both profiles are computed on the same traffic, fully or in part: the same source, and a device in
        common (or one of them takes all devices). Two people behind one gateway pick different devices."""
        if not self.source or self.source != other.source:
            return False
        return "all" in (self.view_key, other.view_key) or bool({*self.device_ips} & {*other.device_ips})

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["view_key"] = self.view_key
        d["reference_mode"] = self.reference_mode
        return d

    @property
    def resolved_in_use(self) -> dict[str, Any] | None:
        """in_use with night_isolated_devices as the keys of the day records (resolve_devices); entries
        that match no device are left out with a warning (a hand-edited profiles.json is not validated)."""
        if not self.in_use or not self.in_use.get("night_isolated_devices"):
            return self.in_use
        keys, unmatched = resolve_devices(self.in_use["night_isolated_devices"],
                                          [{"ip": d.ip, "label": d.label} for d in self.devices], self.all_devices)
        if unmatched and (self.id, tuple(unmatched)) not in _WARNED:    # read on every load: warn once
            _WARNED.add((self.id, tuple(unmatched)))
            log.warning("profile %s: night_isolated_devices %s match no device and are ignored", self.id, unmatched)
        return {**self.in_use, "night_isolated_devices": keys}

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "Profile":
        devs = [Device(**x) if isinstance(x, dict) else Device(str(x)) for x in d.get("devices") or []]
        clinicians = d.get("clinicians") or []
        if not isinstance(clinicians, list):
            raise TypeError("clinicians is not a list")
        return cls(id=d["id"], name=d.get("name") or d["id"], source=d["source"] or "",   # "": no source yet
                   all_devices=bool(d.get("all_devices", True)), devices=devs,
                   baseline_first=d.get("baseline_first"), baseline_last=d.get("baseline_last"),
                   persona=d.get("persona"), reference=d.get("reference"),
                   in_use=d.get("in_use") or None,
                   created_by=d.get("created_by") or None, clinicians=[str(c) for c in clinicians])


def attention_summary(flags: list[dict[str, Any]], seen: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """{flags, alert} for the person list (clinicians and parents).

    flags: open risk flags (kind "risk"; change flags are not counted), alert: an open crisis or
    self-harm site flag. A flag marked as seen stays closed until a new day joins it, as in the
    overview.
    """
    seen = seen or {}

    def is_open(f: dict[str, Any]) -> bool:
        mark = seen.get(f["id"])
        return not (mark and f.get("days") and mark.get("last_day", "") >= max(f["days"]))

    risks = [f for f in flags if f.get("kind", "risk") == "risk" and is_open(f)]
    return {"flags": len(risks), "alert": any(f.get("sensitive") for f in risks)}


def validate(p: Profile, sources: list[str]) -> None:
    if not _ID_RE.match(p.id):
        raise ValueError("id: lowercase letters, digits, - and _, at most 40 characters")
    if not p.name.strip():
        raise ValueError("name is required")
    if p.source:                        # without a source (waiting for the first data) there is nothing to pick
        if p.source not in sources:
            raise ValueError(f"unknown source {p.source!r}")
        if not p.all_devices and not p.devices:
            raise ValueError("choose at least one device, or all devices of the source")
    for d in p.devices:
        if not re.match(r"^[0-9a-fA-F:.]+$", d.ip):
            raise ValueError(f"not an IP address: {d.ip!r}")
    if p.reference is not None and p.reference not in REFERENCE_MODES:
        raise ValueError(f"reference must be one of {', '.join(REFERENCE_MODES)}")
    if p.in_use is not None:
        validate_in_use(p.in_use)
        _, unmatched = resolve_devices(p.in_use.get("night_isolated_devices"),
                                       [{"ip": d.ip, "label": d.label} for d in p.devices], p.all_devices)
        if unmatched:
            raise ValueError(f"in_use.night_isolated_devices: {', '.join(unmatched)} matches no device of this "
                             "profile (use a listed device's name or address"
                             + ("" if p.all_devices else "; this profile picks its devices") + ")")
    if bool(p.baseline_first) != bool(p.baseline_last):
        raise ValueError("baseline needs a first and a last day")
    if p.baseline_first and p.baseline_last and p.baseline_first > p.baseline_last:
        raise ValueError("baseline: first day after last day")


def _is_ip(e: str) -> bool:
    try:
        ipaddress.ip_address(e)
        return True
    except ValueError:
        return False


def resolve_devices(entries: Any, devices: list[dict[str, Any]],
                    all_devices: bool = True) -> tuple[list[str], list[str]]:
    """Device names or IPs as the keys of the day records' per-device counts: a device the profile
    lists is counted under its name, or its IP when it has none (orgs.device_names); a device of the
    source that the profile does not list, under its IP. Entries are stripped and deduplicated; an IP
    of a named device becomes its name. Names must be listed ones. A bare IP that is not listed is
    accepted only when the profile takes all devices of its source (`all_devices`); a profile that
    picks its devices knows every address, so there it is unmatched (a typo such as .23 for .22).
    Without a device list (the export names the devices from devices.csv) entries are taken as they
    are. Returns (keys, unmatched)."""
    by_ip = {str(d.get("ip") or "").strip(): str(d.get("label") or "").strip() for d in devices or []}
    by_ip.pop("", None)
    names = {n for n in by_ip.values() if n}
    keys: list[str] = []
    unmatched: list[str] = []
    for raw in entries or []:
        e = str(raw).strip()
        if not e:
            continue
        if not by_ip or e in names:
            key = e
        elif e in by_ip:
            key = by_ip[e] or e
        elif all_devices and _is_ip(e):
            key = e
        else:
            unmatched.append(e)
            continue
        if key not in keys:
            keys.append(key)
    return keys, unmatched


def carry_in_use(in_use: dict[str, Any] | None, old_devices: list[Device], new_devices: list[Device],
                 all_devices: bool = True, profile_id: str = "", old_all_devices: bool | None = None,
                 source_names: dict[str, str] | None = None) -> tuple[dict[str, Any] | None, list[str]]:
    """in_use kept from the old profile when the form saves it (the form cannot edit in_use), with the
    laptop night rule's devices carried over: a listed device follows its addresses (renamed: the rule
    moves with it; one of a phone's two addresses removed: it stays), a device that is gone leaves the
    list instead of blocking the save; a device that keeps its name but gets a new address keeps the
    rule. A profile that gets its first device list keeps the entries that match it. The old entries are
    read with the old profile's `old_all_devices`, so an entry the new settings no longer allow is
    reported, not lost. When the device list is cleared, the export names the devices itself (by
    `source_names`, the source's names in devices.csv, else by IP), so a listed device is carried over
    to those keys. Returns (in_use, the entries left out), so the form can say what was dropped."""
    if not in_use or not in_use.get("night_isolated_devices"):
        return in_use, []
    old = [{"ip": d.ip, "label": d.label} for d in old_devices]
    new = [{"ip": d.ip, "label": d.label} for d in new_devices]
    keys, _ = resolve_devices(in_use["night_isolated_devices"], old,
                              all_devices if old_all_devices is None else old_all_devices)
    if not new:
        if not old:      # no device list before or now: names from devices.csv or IPs, kept as they are
            return in_use, []
        # the list was cleared: the records now name each device as the export does without one
        names = source_names or {}
        ips_by_key: dict[str, set[str]] = {}
        for d in old_devices:
            ips_by_key.setdefault(d.label.strip() or d.ip.strip(), set()).add(d.ip.strip())
        carried: list[str] = []
        for k in keys:
            for ip in sorted(ips_by_key.get(k, {k})):
                nk = names.get(ip) or ip
                if nk not in carried:
                    carried.append(nk)
        return {**in_use, "night_isolated_devices": carried}, []
    new_key = {d.ip.strip(): (d.label.strip() or d.ip.strip()) for d in new_devices}
    new_names = {d.label.strip() for d in new_devices if d.label.strip()}
    ips_of: dict[str, set[str]] = {}
    for d in old_devices:
        ips_of.setdefault(d.label.strip() or d.ip.strip(), set()).add(d.ip.strip())
    carried: list[str] = []
    dropped: list[str] = []
    for k in keys:
        if old and k in ips_of:                         # a listed device: follow its addresses
            found = [new_key[ip] for ip in sorted(ips_of[k]) if ip in new_key]
            if not found and k in new_names:            # same name, new address (a new lease): keep it
                found = [k]
        else:                                           # no list before, or an unlisted IP: match the new list
            found, _ = resolve_devices([k], new, all_devices)
        if not found:
            dropped.append(k)
        for nk in found:
            if nk not in carried:
                carried.append(nk)
    if dropped:
        log.warning("profile %s: night_isolated_devices %s no longer match a device and were left out",
                    profile_id or "?", dropped)
    return {**in_use, "night_isolated_devices": carried}, dropped


def validate_in_use(in_use: dict[str, Any]) -> None:
    if not isinstance(in_use, dict):
        raise ValueError("in_use must be an object")
    rule = in_use.get("rule")
    if rule is not None and rule not in IN_USE_RULES:
        raise ValueError(f"in_use.rule must be one of {', '.join(IN_USE_RULES)}")
    cutoff = in_use.get("cutoff")
    if cutoff is not None and (isinstance(cutoff, bool) or not isinstance(cutoff, int) or not 1 <= cutoff <= 50):
        raise ValueError("in_use.cutoff: a whole number from 1 to 50")
    exclude = in_use.get("exclude") or []
    if not isinstance(exclude, list) or not all(isinstance(h, str) and _HOST_RE.match(h.strip().lower().rstrip("."))
                                                for h in exclude):
        raise ValueError("in_use.exclude: a list of hostnames")
    dc = in_use.get("device_cutoffs")
    if dc is not None and (not isinstance(dc, dict) or not all(
            isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 50 for k, v in dc.items())):
        raise ValueError("in_use.device_cutoffs: device name or IP -> a whole number from 1 to 50")
    night = in_use.get("night_isolated_devices")
    if night is not None and (not isinstance(night, list) or not all(isinstance(d, str) and d.strip() for d in night)):
        raise ValueError("in_use.night_isolated_devices: a list of device names or IPs")
    hostless = in_use.get("hostless")
    if hostless is not None and (isinstance(hostless, bool) or not isinstance(hostless, int) or hostless < 0):
        raise ValueError("in_use.hostless: packets without a hostname per 5 minutes (0: off)")
    if "timing_from_use" in in_use and not isinstance(in_use["timing_from_use"], bool):
        raise ValueError("in_use.timing_from_use: true or false")
    if "criteria_filter" in in_use and not isinstance(in_use["criteria_filter"], bool):
        raise ValueError("in_use.criteria_filter: true or false")


class ProfileStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.path = settings.home_dir / "profiles.json"

    def sources(self) -> list[str]:
        return list_datasets(self.settings.processed_dir)

    def _defaults(self) -> list[Profile]:
        devices = load_devices(self.settings.devices_csv)
        out = []
        for src in self.sources():
            meta = PERSONAS.get(src)
            if not meta:
                continue
            devs = [Device(ip, d.get("device", "")) for ip, d in sorted(devices.items()) if d.get("dataset") == src]
            out.append(Profile(id=meta["name"].lower(), name=meta["name"], source=src, all_devices=True,
                               devices=devs, persona=src))
        return out

    def _read(self) -> list[Profile] | None:
        """The profiles in the file, None while it does not exist. A file that exists but cannot be read raises
        UnreadableFile, so no save can write a list with only one person over it."""
        data = read_json(self.path, missing=None)
        if data is None:
            return None
        entries = data.get("profiles")
        if not isinstance(entries, list):
            raise UnreadableFile(self.path, 'no "profiles" list')
        try:
            return [Profile.from_json(d) for d in entries]
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            raise UnreadableFile(self.path, f"a profile is incomplete ({type(e).__name__}: {e})") from e

    def _load_locked(self) -> list[Profile]:
        """The profiles, for an operation that holds the lock (locked(self.path)). A missing file gets the scripted
        personas (_defaults), written under that same lock, so a save that ran in between is never overwritten by
        the defaults (process/Registration.md, 3.8)."""
        profiles = self._read()
        if profiles is None:
            profiles = self._defaults()
            if profiles:
                self._save(profiles)
        return profiles

    def all(self) -> list[Profile]:
        """Every profile. A plain read takes no lock; only a missing file with defaults to write does, and
        _load_locked checks again under the lock whether the file is still missing. Without defaults nothing is
        written, so a read-only home (the export's container) can still read."""
        profiles = self._read()
        if profiles is not None:
            return profiles
        if not self._defaults():
            return []
        with locked(self.path):
            return self._load_locked()

    def get(self, pid: str) -> Profile | None:
        return next((p for p in self.all() if p.id == pid), None)

    def _save(self, profiles: list[Profile]) -> None:
        """Only under locked(self.path)."""
        write_json(self.path, {"profiles": [asdict(p) for p in profiles]})

    def upsert(self, p: Profile) -> Profile:
        """Save a profile, new or changed (the id is not checked against the rule for new ids: use create())."""
        validate(p, self.sources())
        with locked(self.path):
            profiles = self._load_locked()
            idx = next((i for i, q in enumerate(profiles) if q.id == p.id), None)
            if idx is None:
                profiles.append(p)
            else:
                profiles[idx] = p
            self._save(profiles)
        return p

    def update(self, pid: str, change: Callable[[Profile], Profile]) -> Profile:
        """Change a stored profile: `change` gets it as it is stored now, read under the lock, and returns the new
        one, which is validated and saved under the same lock. So a change made in between (the fill-in giving a
        waiting person their source, a calibration saving `in_use`, another form) is what `change` builds on, not a
        copy read earlier (review of PR 94). KeyError if there is no such profile; ValueError if the result is not
        valid (nothing is saved then)."""
        sources = self.sources()
        with locked(self.path):
            profiles = self._load_locked()
            idx = next((i for i, q in enumerate(profiles) if q.id == pid), None)
            if idx is None:
                raise KeyError(pid)
            new = change(profiles[idx])
            if new.id != pid:
                raise ValueError("id: an existing profile keeps its id")
            validate(new, sources)
            profiles[idx] = new
            self._save(profiles)
        return new

    def create(self, p: Profile, draw_id: bool = False) -> Profile:
        """Add a new person. `draw_id`: the id is drawn (random_id), again while it is taken; else p.id, which must be
        free. Either way the id must fit the rule for new ids (NEW_ID_RE). ValueError if not, or if taken."""
        sources = self.sources()
        with locked(self.path):
            profiles = self._load_locked()
            taken = {q.id for q in profiles}
            if draw_id:
                pid = random_id()
                while pid in taken:
                    pid = random_id()
                p = replace(p, id=pid)
            elif p.id in taken:
                raise ValueError(f"profile {p.id} exists")
            check_new_id(p.id)
            validate(p, sources)
            profiles.append(p)
            self._save(profiles)
        return p

    def delete(self, pid: str) -> bool:
        with locked(self.path):
            profiles = self._load_locked()
            keep = [p for p in profiles if p.id != pid]
            self._save(keep)
        return len(keep) != len(profiles)

    def fill_in_sources(self) -> list[Profile]:
        """Profiles without a source whose dataset gw_<id>_a has data now get it (process/Registration.md, 3.2), with
        the devices devices.real.csv lists for that dataset (CMN_DEVICES_REAL; add-phone.sh writes the phone there as
        `<id>_phone_vpn,phone,,<ip>,gw_<id>_a`): a phone becomes Device(ip, "Phone"); the device name and the MAC
        are not copied. All devices of the source count, since the dataset holds only this person's devices.
        A dataset that is already another profile's source is left alone and logged: with a chosen id
        (`profiles add --id`) the dataset can be older than the profile, and two people would show the same data
        (review of PR 94). Returns the profiles filled in. Nothing to do: no lock, no write."""
        stored = self.all()
        waiting = [p for p in stored if not p.source]
        if not waiting:
            return []
        sources = self.sources()
        taken = {q.source for q in stored}
        if not any(vpn_dataset(p.id) in sources and vpn_dataset(p.id) not in taken for p in waiting):
            for p in waiting:       # nothing to fill in; a dataset someone else has is logged once
                if vpn_dataset(p.id) in sources:
                    self._taken(p, [q.id for q in stored if q.source == vpn_dataset(p.id)])
            return []
        devices_real = getattr(self.settings, "devices_real", None)
        real = load_devices(devices_real) if devices_real else {}
        filled: list[Profile] = []
        with locked(self.path):
            profiles = self._load_locked()
            for i, p in enumerate(profiles):
                ds = vpn_dataset(p.id)
                if p.source or ds not in sources:
                    continue
                owners = [q.id for q in profiles if q.source == ds]
                if owners:
                    self._taken(p, owners)
                    continue
                devices = [Device(ip, "Phone" if d.get("role") == "phone" else "")
                           for ip, d in sorted(real.items()) if d.get("dataset") == ds]
                new = replace(p, source=ds, all_devices=True, devices=devices or p.devices, persona=None)
                try:
                    validate(new, sources)
                except ValueError as e:
                    if (p.id, ds, str(e)) not in _FILL_WARNED:
                        _FILL_WARNED.add((p.id, ds, str(e)))
                        log.warning("profile %s: %s not filled in (%s)", p.id, ds, e)
                    continue
                if not devices:
                    log.warning("profile %s: %s has data, but %s lists no device for it; source filled in without "
                                "the phone", p.id, ds, devices_real or "CMN_DEVICES_REAL (not set)")
                profiles[i] = new
                filled.append(new)
            if filled:
                self._save(profiles)
        for p in filled:
            log.info("profile %s: source %s filled in with %d device(s)", p.id, p.source, len(p.devices))
        return filled

    @staticmethod
    def _taken(p: Profile, owners: list[str]) -> None:
        key = (p.id, vpn_dataset(p.id), *owners)
        if key not in _FILL_WARNED:
            _FILL_WARNED.add(key)
            log.warning("profile %s: %s is already the source of %s, so it is not filled in; give %s a source in the "
                        "portal, or take the dataset from the other profile", p.id, vpn_dataset(p.id),
                        ", ".join(owners), p.id)


def in_use_rule(p: "Profile") -> dict[str, Any]:
    """How "in use" is counted for this person: {"rule", "cutoff", "version"}.

    The profile's own setting decides (Profile.in_use, e.g. from a calibration night). Without one,
    scripted personas keep the packet rule and everybody else gets CMN_ACTIVE_ORGS (0: packets).
    `version` is the signature the person's day records must carry (their own excluded hosts)."""
    from . import observed, orgs          # here, not at the top: observed is heavy for the profile tools
    iu = p.in_use or {}
    rule = iu.get("rule")
    packets = {"rule": "packets", "cutoff": 0, "version": None, "hostless": 0, "device_cutoffs": None,
               "night_isolated": None}
    if rule == "packets" or (rule is None and p.persona):
        return packets
    cutoff = int(iu.get("cutoff") or observed.active_orgs() or (observed.DEFAULT_ACTIVE_ORGS if rule == "orgs" else 0))
    if cutoff <= 0:
        return packets
    return {"rule": "orgs", "cutoff": cutoff, "version": orgs.signature(iu.get("exclude") or ()),
            "hostless": int(iu.get("hostless") or 0), "device_cutoffs": iu.get("device_cutoffs") or None,
            "night_isolated": (p.resolved_in_use or {}).get("night_isolated_devices") or None}


def main(argv: list[str] | None = None) -> int:
    from .settings import load_settings
    ap = argparse.ArgumentParser(prog="python -m cmn_frontend.profiles",
                                 description="Person profiles of the results portal (<CMN_HOME>/profiles.json).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="add a profile with a chosen id (the portal draws a random one)")
    a.add_argument("--id", required=True, help="lowercase letters, digits and _, e.g. lab_phone")
    a.add_argument("--name", required=True, help="the display name, e.g. 'Lea M.'")
    a.add_argument("--source", default="", help="its dataset; leave out to wait for gw_<id>_a")
    sub.add_parser("fill-in", help="give profiles without a source their dataset gw_<id>_a once it has data")
    for cmd, what in (("assign", "assign a clinician to a person"), ("unassign", "take a clinician off a person")):
        x = sub.add_parser(cmd, help=what)
        x.add_argument("id")
        x.add_argument("username")
    args = ap.parse_args(argv)
    from .audit import COMMAND_LINE, AuditLog
    settings = load_settings()
    store = ProfileStore(settings)
    log_ = AuditLog(settings.home_dir)
    try:
        if args.cmd == "add":
            p = store.create(Profile(args.id.strip(), args.name.strip(), args.source.strip()))
            log_.add("profile_created", COMMAND_LINE, profile=p.id)
            print(f"added {p.id} ({p.name}): " + (f"source {p.source}" if p.source else
                                                  f"waiting for {vpn_dataset(p.id)} (phone {p.id}_phone_vpn)"))
            return 0
        if args.cmd in ("assign", "unassign"):
            return _assign_cli(store, log_, COMMAND_LINE, args.cmd, args.id.strip(), args.username.strip(), settings)
        filled = store.fill_in_sources()
        for p in filled:
            print(f"{p.id}: source {p.source}, devices {', '.join(d.ip for d in p.devices) or 'none listed'}")
        if not filled:
            print("nothing to fill in")
        return 0
    except (ValueError, UnreadableFile) as e:
        print(e, file=sys.stderr)
        return 1


def _assign_cli(store: ProfileStore, log_: Any, by: str, cmd: str, pid: str, username: str, settings: Settings) -> int:
    """`profiles assign` / `unassign` through ProfileStore.update(), so a change made in between is kept. Only
    clinicians (multi with professional) are assigned; the study team may take off the last one (a clinician who
    leaves)."""
    from .auth import UserStore
    if cmd == "assign":
        user = UserStore(settings.home_dir).get(username)
        if user is None or user.role != "multi" or not user.professional:
            print(f"{username} is no clinician (a multi login with professional)", file=sys.stderr)
            return 1

    def change(p: Profile) -> Profile:
        if cmd == "assign":
            if username in p.clinicians:
                raise ValueError(f"{username} is assigned to {pid} already")
            return replace(p, clinicians=[*p.clinicians, username])
        if username not in p.clinicians:
            raise ValueError(f"{username} is not assigned to {pid}")
        return replace(p, clinicians=[c for c in p.clinicians if c != username])
    try:
        p = store.update(pid, change)
    except KeyError:
        print(f"no profile {pid}", file=sys.stderr)
        return 1
    log_.add("clinician_added" if cmd == "assign" else "clinician_removed", by, profile=pid, username=username)
    print(f"{pid}: clinicians {', '.join(p.clinicians) or 'none (any clinician can take the person on)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
