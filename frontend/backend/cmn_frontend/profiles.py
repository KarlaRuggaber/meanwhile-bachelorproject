"""Person profiles: who is monitored, from which traffic source, and which devices are theirs.

A *source* is any folder of Parquet captures in processed_parquet/ (a scripted gateway run or live
home traffic). A *profile* is a person: a name, a source, and either all devices of the source or a
set of device IPs. With a device set, the metrics are computed on that person's traffic only, so
several people behind one router are kept apart. Scripted sources may also have a plan (ground
truth, baseline and clinical phase) and expectations; live sources use the profile's own baseline
period instead.

Stored in <home>/profiles.json. If the file does not exist yet, one profile per scripted persona is
created (all devices of its source, so its numbers stay those of the evaluation).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .groundtruth import load_devices
from .partitions import list_datasets
from .personas import PERSONAS
from .settings import Settings

log = logging.getLogger(__name__)
_WARNED: set[tuple[str, tuple[str, ...]]] = set()     # (profile, unmatched entries) already warned about

REFERENCE_MODES = ("none", "baseline", "all")
IN_USE_RULES = ("packets", "orgs")
_HOST_RE = re.compile(r"^[a-z0-9_]([a-z0-9_.-]{0,252})$")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


@dataclass
class Device:
    ip: str
    label: str = ""


@dataclass
class Profile:
    id: str
    name: str
    source: str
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

    @property
    def reference_mode(self) -> str:
        """Which of this person's days count as typical (reference group) for the others.

        Default: a scripted persona's baseline days (they live an everyday profile without symptoms
        from profiles/tier0-healthy before the clinical phase); nobody else's.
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
        """Folder of this profile's day records inside the cache directory."""
        return self.source if self.view_key == "all" else f"{self.source}/@{self.view_key}"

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
        return cls(id=d["id"], name=d.get("name") or d["id"], source=d["source"],
                   all_devices=bool(d.get("all_devices", True)), devices=devs,
                   baseline_first=d.get("baseline_first"), baseline_last=d.get("baseline_last"),
                   persona=d.get("persona"), reference=d.get("reference"),
                   in_use=d.get("in_use") or None)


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

    def all(self) -> list[Profile]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [Profile.from_json(d) for d in data.get("profiles", [])]
        except FileNotFoundError:
            profiles = self._defaults()
            if profiles:
                self._save(profiles)
            return profiles
        except (OSError, ValueError, KeyError):
            return []

    def get(self, pid: str) -> Profile | None:
        return next((p for p in self.all() if p.id == pid), None)

    def _save(self, profiles: list[Profile]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".tmp-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"profiles": [asdict(p) for p in profiles]}, f, indent=1)
        os.replace(tmp, self.path)

    def upsert(self, p: Profile) -> Profile:
        validate(p, self.sources())
        profiles = self.all()
        idx = next((i for i, q in enumerate(profiles) if q.id == p.id), None)
        if idx is None:
            profiles.append(p)
        else:
            profiles[idx] = p
        self._save(profiles)
        return p

    def delete(self, pid: str) -> bool:
        profiles = self.all()
        keep = [p for p in profiles if p.id != pid]
        self._save(keep)
        return len(keep) != len(profiles)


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
