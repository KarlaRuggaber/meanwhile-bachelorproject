"""A test set of websites for site_eval.py from three public lists, without labelling by hand.

    python -m cmn_frontend.site_testset --curlie curlie.csv.gz --osm ch.tsv --disconnect services.json --out new-sites.tsv

- **Curlie** (DOI 10.6084/m9.figshare.19406693, CC BY): a web directory sorted by human editors, April 2021.
- **OpenStreetMap** Switzerland (ODbL): places with a type and a website; small, local sites. Query: OSM_QUERY.
- **Disconnect** tracker list (CC BY-NC-SA): domains used for advertising or analytics only.

Which entry of a list means which category is fixed here (three rules were corrected after looking at a first
sample, before any model saw a host), and the sample is drawn with a fixed seed, so nobody
picks sites. Only whole sites count (no page below a domain). Left out: hosts of the development set, hosts the
fixed lists decide, and hosts with two different answers. The lists and the result stay out of git: the website
of a practice can carry a person's name.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import importlib
import json
import random
import re
import sys
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote

from . import orgs, site_eval, sites

SEED = 20261201
# How many hosts per (category, flag, source). flag: "yes" the flag is right, "no" it is wrong.
QUOTA: dict[tuple[str, str, str], int] = {
    ("help", "no", "osm"): 25, ("help", "no", "curlie"): 15,
    ("health", "yes", "osm"): 18, ("health", "yes", "curlie"): 7,          # hospitals and clinics: health + flag
    ("health", "no", "osm"): 15,                                            # pharmacies and dentists
    ("work_study", "no", "osm"): 10, ("work_study", "no", "curlie"): 5,
    ("shopping", "no", "osm"): 8, ("shopping", "no", "curlie"): 12,
    ("news", "no", "osm"): 5, ("news", "no", "curlie"): 10,
    ("games", "no", "curlie"): 8, ("streaming", "no", "curlie"): 8, ("other", "no", "curlie"): 24,
    ("ads_tracking", "no", "disconnect"): 80,
}
OSM_QUERY = """[out:csv(::type,"healthcare","amenity","social_facility","office","shop","healthcare:speciality","website","contact:website";true;"\\t")][timeout:120];
area["ISO3166-1"="CH"][admin_level=2]->.ch; (nwr(area.ch)["healthcare"]["website"]; nwr(area.ch)["healthcare"]["contact:website"];
 nwr(area.ch)["amenity"~"^(hospital|clinic|doctors|pharmacy|university|college|school|counselling)$"]["website"];
 nwr(area.ch)["amenity"~"^(hospital|clinic|doctors|pharmacy|university|college|counselling)$"]["contact:website"];
 nwr(area.ch)["social_facility"]["website"]; nwr(area.ch)["office"="newspaper"]["website"];
 nwr(area.ch)["shop"~"^(clothes|electronics|furniture|books|toys|sports|shoes|computer)$"]["website"];); out;"""

# Curlie paths (after the language), first match wins; None: left out on purpose. Swiss sites only (.ch) except
# where Switzerland has few.
CURLIE: list[tuple[str, str, bool, tuple[str, str] | None]] = [      # language, pattern, only .ch, (category, flag)
    ("de", r"^Gesundheit/Psyche/(Aus-|.*Weiterbildung|Beratung/Paar|.*Coaching)", False, None),
    ("de", r"^Gesundheit/Psyche/(Psychotherapie/Psychotherapeuten|Beratung|Selbsthilfe|Krankheiten|Störungen)", False, ("help", "no")),
    # hospitals for everything; the other paths are clinics of one field (eyes, plastic surgery, ...)
    ("de", r"^Gesundheit/Krankenhäuser_und_Kliniken/(Allgemeine_Krankenhäuser|Universitätskliniken)", False, ("health", "yes")),
    ("de", r"^Online-Shops/(?!Gesundheit)", True, ("shopping", "no")),
    ("de", r"^Regional/Europa/Schweiz/(.*/)?Nachrichten_und_Medien/(Zeitungen|Aktuelle_Nachrichten)", True, ("news", "no")),
    ("de", r"^Medien/(Zeitungen|Nachrichtenagenturen)", True, ("news", "no")),
    # radio; local TV stations are news sites as well, so only networks
    ("de", r"^Regional/Europa/Schweiz/(.*/)?Nachrichten_und_Medien/Radio", True, ("streaming", "no")),
    ("de", r"^Regional/Europa/Schweiz/(.*/)?Bildung(/.*)?$", True, ("work_study", "no")),
    ("de", r"^Spiele/Computerspiele", False, ("games", "no")),
    ("en", r"^Arts/Television/Networks/Cable", False, ("streaming", "no")),
    ("de", r"^(Regional/Europa/Schweiz/(.*/)?(Gastgewerbe|Sport|Bauwesen|Verkehr)|Wirtschaft/(Bauwesen|Finanzgewerbe)|Sport/|"
           r"Freizeit/Reisen)", True, ("other", "no")),
]

Entry = tuple[str, str, str, str]        # host, category, flag, source


def whole_site(url: Any) -> str | None:
    """The host of a URL that stands for a whole website (no page below it, no subdomain but www)."""
    m = re.match(r"^\s*(?:https?://)?([^/?#:\s]+)(?::\d+)?([/?#]\S*)?\s*$", str(url or ""), re.I)
    if not m or (m.group(2) or "/").rstrip("/").lower() not in ("", "/de", "/fr", "/it", "/en", "/index.html", "/index.php"):
        return None
    h = orgs.normalise_host(m.group(1))
    c = sites.clean_host(h)
    return c if c and c == orgs.organisation(c) and h in (c, "www." + c) else None


def curlie(path: Path) -> Iterator[Entry]:
    rules = [(lang, re.compile(p), ch, what) for lang, p, ch, what in CURLIE]
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 5 or row[4] not in ("de", "en"):
                continue
            label = unquote(row[3]).strip("/").split("/", 1)
            if len(label) < 2:
                continue
            for lang, p, only_ch, what in rules:
                if row[4] == lang and p.search(label[1]):
                    h = whole_site(row[1]) if what else None
                    if h and (not only_ch or h.endswith(".ch")):
                        yield h, what[0], what[1], "curlie"
                    break


def osm(path: Path) -> Iterator[Entry]:
    with open(path, encoding="utf-8", newline="") as f:
        for x in csv.DictReader(f, delimiter="\t"):
            hc, am, sp = x.get("healthcare") or "", x.get("amenity") or "", x.get("healthcare:speciality") or ""
            psych = re.search(r"psych", f"{hc} {sp} {x.get('website')}", re.I)
            if hc in ("psychotherapist", "counselling") or am == "counselling":
                what = ("help", "no")
            elif (hc == "hospital" or am == "hospital") and not psych and not sp:
                what = ("health", "yes")            # a hospital of no one field
            elif hc in ("pharmacy", "dentist") or am == "pharmacy":
                what = ("health", "no")
            elif am in ("school", "university", "college"):
                what = ("work_study", "no")
            elif x.get("office") == "newspaper":
                what = ("news", "no")
            elif x.get("shop"):
                what = ("shopping", "no")
            else:
                continue
            for url in {x.get("website"), x.get("contact:website")}:
                h = whole_site(url)
                if h:
                    yield h, *what, "osm"


def disconnect(path: Path, only: bool = True) -> Iterator[Entry]:
    """Domains listed for advertising or analytics: for nothing else (only, the test set), or also as fingerprinting or
    email tracking (doubleclick.net), but never ones that are content or a network as well (bing.com, facebook.com)."""
    cats = json.loads(path.read_text(encoding="utf-8"))["categories"]
    seen: dict[str, set[str]] = {}
    for cat, entries in cats.items():
        for e in entries:
            for company in e.values():
                for key, doms in company.items():
                    for d in doms if isinstance(doms, list) else []:
                        if isinstance(d, str):
                            seen.setdefault(d.lower(), set()).add(cat)
    for d, c in seen.items():
        h = whole_site(d)
        ads = {"Advertising", "Analytics"}
        if h and (c <= ads if only else c & ads and not c & {"Content", "Social"}):
            yield h, "ads_tracking", "no", "disconnect"


def build(entries: list[Entry], common: Any, seed: int = SEED,
          quota: dict[tuple[str, str, str], int] = QUOTA) -> tuple[list[Entry], dict[str, Any]]:
    """The sample, and how many hosts there were to choose from."""
    truth, _, ambiguous = site_eval.test_set(common)
    lists = sites.fixed_lists(common)
    used = set(truth) | set(ambiguous)
    answers: dict[str, set[tuple[str, str]]] = {}
    source: dict[str, str] = {}
    for h, c, fl, src in entries:
        answers.setdefault(h, set()).add((c, fl))
        source.setdefault(h, src)
    pools: dict[tuple[str, str, str], list[str]] = {}
    for h, a in answers.items():
        if len(a) == 1 and h not in used and sites.list_category(h, lists)[0] is None:
            (c, fl), = a
            pools.setdefault((c, fl, source[h]), []).append(h)
    out: list[Entry] = []
    info: dict[str, Any] = {"two_answers": sum(len(a) > 1 for a in answers.values()), "pools": {}}
    for key in sorted(quota):
        pool = sorted(pools.get(key, []))
        take = random.Random(f"{seed}/{'/'.join(key)}").sample(pool, min(quota[key], len(pool)))
        info["pools"]["/".join(key)] = [len(take), len(pool)]
        out += [(h, *key) for h in sorted(take)]
    return out, info


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m cmn_frontend.site_testset", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("curlie", "osm", "disconnect", "out"):
        ap.add_argument(f"--{name}", type=Path, required=True)
    args = ap.parse_args(argv)
    from . import daily
    from .settings import load_settings
    daily.load_metric_code(load_settings().app_dir)
    entries = [*curlie(args.curlie), *osm(args.osm), *disconnect(args.disconnect)]
    rows, info = build(entries, importlib.import_module("metrics.common"))
    text = "host\tcategory\tflag\tsource\n" + "".join("\t".join(r) + "\n" for r in rows)
    args.out.write_text(text, encoding="utf-8")
    print(json.dumps(info, indent=1))
    print(f"{len(rows)} hosts, sha256 {hashlib.sha256(text.encode()).hexdigest()[:16]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
