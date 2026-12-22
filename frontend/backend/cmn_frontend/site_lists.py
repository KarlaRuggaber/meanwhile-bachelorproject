"""Public website lists as a local lookup, asked before any model (sites.Categories).

    python -m cmn_frontend.site_lists --curlie curlie.csv.gz --osm ch.tsv --disconnect services.json --out <home>/site_lists.sqlite

The same three lists as site_testset.py: Curlie (a directory sorted by editors, 2021), OpenStreetMap Switzerland,
Disconnect (trackers). Nothing is sent; the file is built once from downloaded lists, stays on this machine and is not in
git (licences, and websites of practices can carry names).

A site is decided only when the lists agree:

- several entries of one site: "other" gives way to a specific kind; help and health together are health with the flag;
  any other contradiction decides nothing, so the model is asked;
- a tracker domain that is also in a directory decides nothing;
- "other" is weak: used only when the model cannot tell (a directory files large services such as microsoft.com under
  business).

Directories say what a site is as a whole, so only whole sites are taken (no page of a site, no subdomain).
"""

from __future__ import annotations

import argparse
import csv
import gzip
import os
import re
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator
from urllib.parse import unquote

from . import orgs, site_testset, sites

FILE = "site_lists.sqlite"
VERSION = "1"
UNDECIDED = "undecided"        # an entry that must not be filed as "other": only says that the site is not simple
WEAK = "other"

_HELP = re.compile(r"^(Mental_Health|Psyche|Psychotherapie|Psychotherapeuten|Psychologen_und_Psychotherapeuten|Santé_mentale|"
                   r"Psychothérapeutes|Psychologues|Mentale|Suicide|Suizidalität|Psychologists|Psychiatrie_und_Suchtkliniken)$")
_HELP_NOT = re.compile(r"Weiterbildung|Ausbildung|Professional_Resources|Products|Publications|Education|Formation|Coaching|Paar-|"
                       r"Organisations_professionnelles|Software|Neurodevelopmental")
_HOSPITAL = re.compile(r"^(Hospitals|Allgemeine_Krankenhäuser|Universitätskliniken|Hôpitaux_et_cliniques|"
                       r"Centres_hospitaliers_universitaires_\(CHU\)|Aziende_Ospedaliere|Ospedali_e_Istituti_di_Cura)$")
_ANIMALS = re.compile(r"^(Animal|Animals|Tiere|Tierkliniken|Animaux|Animali|Pets|Veterinary.*|Haustiere)$")
_HEALTH = re.compile(r"^(Health|Gesundheit|Santé|Salute)$")
_STUDY = re.compile(r"^(Education|Bildung|Enseignement_.*|Istruzione)$")
_NEWS = re.compile(r"^(Newspapers|Zeitungen|Journaux|Quotidiani|Giornali)$")
_RADIO = re.compile(r"^Radio$")
_VIDEO_GAMES = re.compile(r"^(Video_Games|Computerspiele|Jeux_vidéo|Videogiochi)$")
_SHOP_TOP = frozenset({"Shopping", "Online-Shops", "Boutiques_en_ligne", "Acquisti_Online"})
_OTHER_TOP = frozenset({"Business", "Wirtschaft", "Commerce_et_économie", "Affari", "Society", "Gesellschaft", "Société", "Società",
                        "Recreation", "Freizeit", "Loisirs", "Tempo_Libero", "Sports", "Sport", "Home", "Zuhause", "Maison", "Casa",
                        "Arts", "Kultur", "Arte", "Regional", "Régional", "Regionale"})
# Never filed as "other" because of where it stands: such a site may be about what "help" is about.
_SENSITIVE = re.compile(r"psych|mental|suicid|suizid|seelsorge|selbsthilfe|entraide|counsel|krise|crisis|sucht|addict|abuse|"
                        r"missbrauch|gewalt|violence|trauer|grief|beratungsstelle|esoter", re.I)


def curlie_category(path: str) -> tuple[str, bool] | None:
    """(category, flag) of a Curlie path without its language, (UNDECIDED, False), or None (says nothing)."""
    segs = path.strip("/").split("/")
    top = segs[0]
    if any(_ANIMALS.match(x) for x in segs):
        return WEAK, False
    if top in _SHOP_TOP:
        return (UNDECIDED, False) if _SENSITIVE.search(path) else ("shopping", False)
    health_branch = any(_HEALTH.match(x) for x in segs)
    if any(_HELP.match(x) for x in segs) and top not in ("Business", "Wirtschaft", "Commerce_et_économie", "Affari"):
        return (UNDECIDED, False) if _HELP_NOT.search(path) else ("help", False)
    if any(_HOSPITAL.match(x) for x in segs) and top not in ("Business", "Wirtschaft", "Society", "Gesellschaft"):
        return "health", True
    if _SENSITIVE.search(path):
        return UNDECIDED, False
    if health_branch:
        return "health", False
    if any(_STUDY.match(x) for x in segs):
        return "work_study", False
    if any(_NEWS.match(x) for x in segs) and top not in ("Business", "Wirtschaft"):
        return "news", False
    if any(_RADIO.match(x) for x in segs) and not {"Industry", "Personalities", "Tributes", "Amateur_Radio", "Amateurfunk"} & set(segs):
        return "streaming", False
    if any(_VIDEO_GAMES.match(x) for x in segs):
        return "games", False
    if any(re.match(r"^(News_and_Media|Nachrichten_und_Medien|Actualité_et_médias|Television|Fernsehen|Télévision|Media|Medien)$", x)
           for x in segs):
        return UNDECIDED, False
    if top in ("News", "Actualité", "Notizie"):
        return "news", False
    return (WEAK, False) if top in _OTHER_TOP else None


def curlie_entries(path: Path) -> Iterator[tuple[str, str, bool, str]]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 5 or row[4] not in ("de", "en", "fr", "it"):
                continue
            label = unquote(row[3]).strip("/").split("/", 1)
            what = curlie_category(label[1]) if len(label) == 2 else None
            h = site_testset.whole_site(row[1]) if what else None
            if h:
                yield h, what[0], what[1], "curlie"


def osm_entries(path: Path) -> Iterator[tuple[str, str, bool, str]]:
    for h, cat, flag, src in site_testset.osm(path):
        yield h, cat, flag == "yes", src


def disconnect_entries(path: Path) -> Iterator[tuple[str, str, bool, str]]:
    for h, cat, _, src in site_testset.disconnect(path, only=False):
        yield h, cat, False, src


def decide(entries: Iterable[tuple[str, bool]]) -> tuple[str, bool] | None:
    """What all entries of one site say together, or None."""
    entries = list(entries)
    cats = {c for c, _ in entries}
    unsure = UNDECIDED in cats
    cats -= {UNDECIDED}
    if cats - {WEAK}:
        cats -= {WEAK}
    if cats == {"help", "health"}:
        return "health", True
    if len(cats) != 1 or (unsure and cats != {"help"} and cats != {"health"}):
        return None
    (cat,) = cats
    return cat, cat not in sites.NO_FLAG and any(fl for c, fl in entries if c == cat)


def collect(entries: Iterable[tuple[str, str, bool, str]]) -> dict[str, tuple[str, int, str]]:
    """host -> (category, flag, sources) for every site the lists agree on."""
    by: dict[str, list[tuple[str, bool, str]]] = {}
    for h, c, fl, src in entries:
        by.setdefault(h, []).append((c, fl, src))
    out = {}
    for h, es in by.items():
        d = decide((c, fl) for c, fl, _ in es)
        if d:
            out[h] = (d[0], int(d[1]), "+".join(sorted({s for _, _, s in es})))
        elif any(c == "ads_tracking" for c, _, _ in es):
            out[h] = (UNDECIDED, 0, "+".join(sorted({s for _, _, s in es})))     # tracker and directory: ask
    return out


def write(table: dict[str, tuple[str, int, str]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".sqlite")
    os.close(fd)
    db = sqlite3.connect(tmp)
    with db:
        db.execute("create table site (host text primary key, category text not null, flag integer not null, source text not null) without rowid")
        db.executemany("insert into site values (?, ?, ?, ?)", ((h, *v) for h, v in sorted(table.items())))
        db.execute("create table meta (key text primary key, value text)")
        db.executemany("insert into meta values (?, ?)", [("version", VERSION), ("sites", str(len(table))),
                                                          ("built", datetime.now(timezone.utc).isoformat(timespec="seconds"))])
    db.close()
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class Lookup:
    """The built file, read-only. Without a (readable) file it knows nothing."""

    def __init__(self, path: Path):
        self._db: sqlite3.Connection | None = None
        self._cache: dict[str, tuple[str, bool] | None] = {}
        if Path(path).is_file():
            try:
                db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)
                if db.execute("select value from meta where key = 'version'").fetchone() == (VERSION,):
                    self._db = db
            except sqlite3.Error:
                pass

    def _get(self, host: str) -> tuple[str, bool] | None:
        if self._db is None:
            return None
        if host not in self._cache:
            try:
                r = self._db.execute("select category, flag from site where host = ?", (host,)).fetchone()
            except sqlite3.Error:
                r = None
            self._cache[host] = (r[0], bool(r[1])) if r and (r[0] in sites.CATEGORIES or r[0] == UNDECIDED) else None
        return self._cache[host]

    def of(self, host: str) -> tuple[str, bool, bool] | None:
        """(category, flag, final). Final: the site itself, or any host of a tracker domain. For another host of a listed
        site it is a hint only (an ad server of a shop is not the shop); "other" is always a hint."""
        own = self._get(host)
        dom = orgs.organisation(host)
        entry = own or (self._get(dom) if dom != host else None)
        if entry is None or entry[0] == UNDECIDED:
            return None
        cat, flag = entry
        final = cat == "ads_tracking" or (own is not None and cat != WEAK)
        return cat, flag, final


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m cmn_frontend.site_lists", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("curlie", "osm", "disconnect", "out"):
        ap.add_argument(f"--{name}", type=Path, required=True)
    args = ap.parse_args(argv)
    table = collect([*curlie_entries(args.curlie), *osm_entries(args.osm), *disconnect_entries(args.disconnect)])
    write(table, args.out)
    n: dict[str, int] = {}
    for c, _, _ in table.values():
        n[c] = n.get(c, 0) + 1
    print(f"{len(table)} sites: " + ", ".join(f"{c} {k}" for c, k in sorted(n.items(), key=lambda x: -x[1]))
          + f"; with the flag {sum(fl for _, fl, _ in table.values())}; {args.out.stat().st_size // 1_000_000} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
