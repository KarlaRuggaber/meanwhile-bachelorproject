"""Privacy check of the demo snapshot before every demo build (process/DemoPortal.md, section 7).

Fails (exit 1) when frontend/demo/data/ holds anything about real people, our machines or our network:
dataset names other than the three scripted ones, addresses other than the personas' devices, tailnet names, MAC
addresses, file paths, local user and host names, the real portal's login names, key-like strings, and, in the
persona views, what v3 hides from a person (condition, crisis sites, expected outcomes, scripted dataset names).

    python3 frontend/demo/check_snapshot.py [frontend/demo/data]

Uses only the standard library, so it runs before the web build without the backend's venv.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import sys
from pathlib import Path
from typing import Any, Iterator

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DATASETS = {"gw_insomnia_a", "gw_mdd_suicidality_a", "gw_social_anxiety_a"}
GATEWAY = "10.42.1.1"
CONDITIONS = ("Insomnia", "Major depressive", "Social anxiety", "suicidality", "MDD")
SECRETS = re.compile(r"sk-ant|api_key|apikey|password|refresh_token|access_token|client_secret|BEGIN [A-Z ]*KEY",
                     re.IGNORECASE)
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
MAC = re.compile(r"\b(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}\b")
DATASET = re.compile(r"\bgw_[a-z0-9_]+")
PATH = re.compile(r"(?:/Users/|/home/|/opt/|/var/lib|/private/|/etc/)[\w.-]")
TAILNET = re.compile(r"\.ts\.net\b|\btailscale\b|\btailnet\b", re.IGNORECASE)


def persona_ips() -> set[str]:
    out = {GATEWAY}
    for line in (REPO / "traffic-runner" / "config" / "devices.csv").read_text().splitlines():
        parts = line.split(",")
        if len(parts) >= 5 and parts[4].strip() in DATASETS:
            out.add(parts[3].strip())
    return out


def local_names(demo_logins: set[str]) -> set[str]:
    """Our user and host names, and the real portal's login names (read here, never written anywhere)."""
    names = {Path.home().name, os.environ.get("USER", ""), socket.gethostname().split(".")[0],
             "minipc", "thinkcentre", "cmn-gateway"}
    users = Path(os.environ.get("CMN_HOME", "~/cmn-data/frontend")).expanduser() / "users.json"
    try:
        data = json.loads(users.read_text())
        entries = data if isinstance(data, list) else data.get("users", [])
        names |= {u.get("username", "") for u in entries if isinstance(u, dict)}
    except (OSError, ValueError):
        pass
    return {n for n in names if len(n) >= 4 and n.lower() not in demo_logins}


def filled_keys(v: Any) -> Iterator[str]:
    """Keys with a value: v3 keeps some keys in the person view but empties them (api.for_person)."""
    if isinstance(v, dict):
        for k, x in v.items():
            if x not in (None, "", [], {}, False):
                yield k
            yield from filled_keys(x)
    elif isinstance(v, list):
        for x in v:
            yield from filled_keys(x)


def person_view(rel: Path) -> bool:
    """A file a person login gets that comes from their profile (not config.json, which v3 sends to persons too)."""
    return rel.parts[0] != "demo-clinician" and len(rel.parts) > 1 and rel.parts[1] == "profiles"


def check(data: Path) -> list[str]:
    problems: list[str] = []
    logins = json.loads((data / "logins.json").read_text())
    allowed_ips = persona_ips()
    names = local_names({n.lower() for n in logins} | {"ben", "maria", "carl"})
    name_re = re.compile(r"\b(" + "|".join(re.escape(n) for n in sorted(names)) + r")\b", re.IGNORECASE) if names else None
    files = sorted(data.rglob("*.json"))
    for f in files:
        rel = f.relative_to(data)
        text = f.read_text()
        where = str(rel)
        for ds in set(DATASET.findall(text)) - DATASETS:
            problems.append(f"{where}: dataset {ds}")
        for ip in set(IPV4.findall(text)):
            try:
                ipaddress.ip_address(ip)
            except ValueError:
                continue
            if ip not in allowed_ips:
                problems.append(f"{where}: address {ip}")
        if MAC.search(text):
            problems.append(f"{where}: MAC address")
        if TAILNET.search(text):
            problems.append(f"{where}: tailnet name")
        if PATH.search(text):
            problems.append(f"{where}: file path")
        if SECRETS.search(text):
            problems.append(f"{where}: key-like string {SECRETS.search(text).group(0)!r}")
        if name_re and (m := name_re.search(text)):
            problems.append(f"{where}: local or login name {m.group(0)!r}")
        if person_view(rel):
            body = json.loads(text)
            ks = set(filled_keys(body))
            for k in ("site_visits", "expected", "condition"):
                if k in ks:
                    problems.append(f"{where}: {k!r} filled in a person view")
            for c in CONDITIONS:
                if c.lower() in text.lower():
                    problems.append(f"{where}: condition {c!r} in a person view")
            for ds in DATASETS:
                if ds in text:
                    problems.append(f"{where}: dataset {ds} in a person view")
    if not files:
        problems.append(f"{data}: no snapshot files")
    return problems


def main(argv: list[str]) -> int:
    data = Path(argv[1]) if len(argv) > 1 else HERE / "data"
    if not (data / "logins.json").exists():
        print(f"no snapshot in {data}: run frontend/demo/snapshot.py first", file=sys.stderr)
        return 1
    problems = check(data)
    for p in problems:
        print(p, file=sys.stderr)
    if problems:
        print(f"{len(problems)} problem(s): the demo is not built", file=sys.stderr)
        return 1
    print(f"snapshot check passed ({sum(1 for _ in data.rglob('*.json'))} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
