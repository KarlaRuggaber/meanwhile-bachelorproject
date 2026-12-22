"""Snapshot of the v3 API for the static demo portal (process/DemoPortal.md, section 3).

Starts the real API in-process (FastAPI's TestClient, no port) on a clean, temporary copy of the three scripted
personas' data, logs in as the demo clinician and as Ben, Maria and Carl, and saves every answer the web app reads
as JSON under frontend/demo/data/<login>/, with a manifest that maps each request to its file and status.

    frontend/backend/.venv/bin/python frontend/demo/snapshot.py [--data ~/cmn-data] [--out frontend/demo/data]

Only the day records up to the scripted run's last day (LAST_DAY, --last-day) are used: the gateway kept writing
partitions after the run ended, with no persona behind them. The recorded assistant answers are only copied when
they were recorded on the same data (data_fingerprint); otherwise the snapshot stops.

The real ~/cmn-data/frontend (logins, people, care plans, notes, keys) is never read: the API only sees a
temporary home with the seed in demo/seed/seed.json, which is saved through the API like any clinician's input.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parent
sys.path.insert(0, str(FRONTEND / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from cmn_frontend import auth  # noqa: E402
from cmn_frontend.api import create_app  # noqa: E402
from cmn_frontend.settings import REPO_ROOT, Settings  # noqa: E402

# profile id -> dataset of the scripted persona (profiles.ProfileStore._defaults names them after PERSONAS)
DATASETS = {"ben": "gw_insomnia_a", "maria": "gw_mdd_suicidality_a", "carl": "gw_social_anxiety_a"}
SEED = HERE / "seed" / "seed.json"
DEFAULT_OUT = HERE / "data"
RECORDINGS = HERE / "recordings"
# The scripted run's last day (process/process.md: profile phase 09.11.–22.11., runner logs end on the 22nd)
LAST_DAY = "2026-11-22"
DAY_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")

# Environment the API reads on its own: none of it may reach the snapshot (keys, mail, wearables, settings that
# point at the real data). Settings come from the Settings object below, not from the environment.
SECRET_ENV = re.compile(r"^(CMN_|ANTHROPIC_|SMTP_|MAIL_|GOOGLE_|FITBIT_|OPENAI_)")

# A value that is a file path names a user, a machine or a folder: emptied before writing (section 3)
PATH_RE = re.compile(r"^(/Users/|/home/|/opt/|/var/|/private/|/etc/|[A-Za-z]:\\)")


def clean_environment() -> list[str]:
    """Drop every variable the API would read for keys, mail, wearables or paths. Returns their names."""
    dropped = sorted(k for k in os.environ if SECRET_ENV.match(k))
    for k in dropped:
        del os.environ[k]
    return dropped


def smallest_partition(folder: Path) -> Path:
    parts = sorted(folder.glob("*.parquet"), key=lambda p: p.stat().st_size)
    if not parts:
        raise SystemExit(f"no partitions in {folder}")
    return parts[0]


def build_settings(data: Path, work: Path, last_day: str = LAST_DAY) -> Settings:
    """A clean environment in `work`: the three personas' day records up to `last_day`, plans and runner logs, and
    one partition per dataset (the personas are only created for datasets found in processed/,
    profiles.ProfileStore._defaults; the device list comes from the day records, so one partition is enough). The
    home folder starts empty. Stops when the day records end before `last_day`."""
    processed, run, cache, home = work / "processed", work / "run", work / "cache", work / "home"
    for d in (processed, run, cache, home):
        d.mkdir(parents=True)
    for ds in DATASETS.values():
        src = data / "frontend_cache" / ds
        if not any(src.glob("*.json")):
            raise SystemExit(f"no day records in {src}: run the export for {ds} first")
        days = sorted(f for f in src.glob("*.json") if DAY_FILE.match(f.name))
        if not days or days[-1].stem < last_day:
            raise SystemExit(f"the day records in {src} end on {days[-1].stem if days else '-'}, the run on "
                             f"{last_day}: copy them again from the gateway (process/DemoPortal.md, Built)")
        (cache / ds).mkdir()
        for f in days:
            if f.stem <= last_day:
                shutil.copy2(f, cache / ds / f.name)
        (processed / ds).mkdir()
        part = smallest_partition(data / "processed_parquet" / ds)
        shutil.copy2(part, processed / ds / part.name)
        for suffix in (".csv", ".state.jsonl"):
            f = data / "run" / f"{ds}{suffix}"
            if f.exists():
                shutil.copy2(f, run / f.name)
    app_dir = REPO_ROOT / "app_pcap_to_dsm5" / "app"
    return Settings(data_dir=work, processed_dir=processed, run_dir=run, daily_tables=work / "eval",
                    cache_dir=cache, app_dir=app_dir, fasl_config=app_dir / "fasl_config.json",
                    fasl_config_people=app_dir / "fasl_config_people.json",
                    devices_csv=REPO_ROOT / "traffic-runner" / "config" / "devices.csv",
                    web_dist=work / "no-dist", home=home, devices_real=None)


# Fields of a day record that only say when and with which code it was computed (and the in-use slots behind the
# partial-night marks, which the assistant does not get). They change on every recompute, with no value changing, so
# the fingerprint leaves them out (review of PR 99). At the top level and in "activity".
VOLATILE = frozenset({"computed_at", "code_version", "in_use_signature", "orgs_version", "seconds",
                      "recorded_slots", "own_slots"})


def stable_record(record: dict[str, Any]) -> bytes:
    """The day record without its VOLATILE fields, as JSON in a fixed key order."""
    body = {k: v for k, v in record.items() if k not in VOLATILE}
    if isinstance(body.get("activity"), dict):
        body["activity"] = {k: v for k, v in body["activity"].items() if k not in VOLATILE}
    return json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def data_fingerprint(settings: Settings) -> dict[str, dict[str, Any]]:
    """Per persona: the last day, a hash per day record (without its VOLATILE fields) and of the runner log, and one
    over all of them. Saved with the recorded answers, so a snapshot of other data cannot replay answers about days
    it does not show; a recompute that changes no value keeps it. Keyed by the profile id, not the dataset, whose
    name says the scripted condition."""
    out: dict[str, dict[str, Any]] = {}
    for pid, ds in DATASETS.items():
        days = {f.stem: hashlib.sha256(stable_record(json.loads(f.read_text()))).hexdigest()[:16]
                for f in sorted((settings.cache_dir / ds).glob("*.json"))}
        log = settings.run_dir / f"{ds}.state.jsonl"
        runner = hashlib.sha256(log.read_bytes()).hexdigest()[:16] if log.exists() else ""
        whole = hashlib.sha256(json.dumps([days, runner], sort_keys=True).encode()).hexdigest()
        out[pid] = {"last_day": max(days, default=""), "sha256": whole, "days": days, "runner_log": runner}
    return out


def timeline_part(tl: dict[str, Any]) -> bytes:
    """What the assistant's answers rest on beyond the day records: per day the period, whether it is complete and
    the likelihoods, the gate per period, the flags and the criteria's weights, as the API computes them. A change in
    the API's code (which day counts as complete, how a flag is set) changes it while the day records stay the same
    (review of PR 99)."""
    days = [[d["date"], d.get("phase"), d.get("complete"),
             {c: None if v is None else round(v, 6) for c, v in sorted((d.get("L") or {}).items())}]
            for d in tl.get("days", [])]
    part = {"days": days, "gate": tl.get("gate"), "flags": (tl.get("observed") or {}).get("flags"),
            "criteria": tl.get("criteria")}
    return json.dumps(part, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def add_timelines(fingerprint: dict[str, dict[str, Any]], client: TestClient) -> dict[str, dict[str, Any]]:
    """The fingerprint with each persona's timeline hash (timeline_part, as the clinician's API gives it)."""
    out = {pid: dict(v) for pid, v in fingerprint.items()}
    for pid, v in out.items():
        tl = check(client.get(f"/api/profiles/{pid}"), f"timeline {pid}")
        v["timeline"] = hashlib.sha256(timeline_part(tl)).hexdigest()[:16]
    return out


def fingerprint_for(data: Path, last_day: str = LAST_DAY, seed_path: Path = SEED) -> dict[str, dict[str, Any]]:
    """The full fingerprint of a data folder, as snapshot() computes it (for tests and for re-stamping recordings)."""
    clean_environment()
    seed = json.loads(seed_path.read_text())
    with tempfile.TemporaryDirectory(prefix="cmn-demo-fp-") as tmp:
        settings = build_settings(data, Path(tmp), last_day)
        passwords = add_logins(settings, seed)
        doc = login(create_app(settings), "demo-clinician", passwords["demo-clinician"])
        save_seed(doc, seed)
        return add_timelines(data_fingerprint(settings), doc)


def fingerprint_differences(saved: dict[str, Any] | None, now: dict[str, Any]) -> list[str]:
    """What differs, per persona, in words: which days, the runner log or the persona itself."""
    saved = saved or {}
    out = []
    for pid in sorted(set(saved) | set(now)):
        a, b = saved.get(pid), now.get(pid)
        if a == b:
            continue
        if not a or not b or "days" not in a:
            out.append(f"{pid}: {'not in the recording' if not a else 'not in this snapshot' if not b else 'recorded before day hashes were saved'}")
            continue
        days = sorted(d for d in set(a["days"]) | set(b["days"]) if a["days"].get(d) != b["days"].get(d))
        what = []
        if days:
            what.append(f"changed on {len(days)} day{'s' if len(days) > 1 else ''} "
                        f"({', '.join(days[:5])}{', …' if len(days) > 5 else ''})")
        if a.get("runner_log") != b.get("runner_log"):
            what.append("runner log changed")
        if a.get("timeline") != b.get("timeline"):
            what.append("timeline changed (periods, complete days, likelihoods, flags or weights)")
        out.append(f"{pid}: {', '.join(what) or 'last day changed'}")
    return out


def check_recording(rec: Path, fingerprint: dict[str, dict[str, Any]]) -> None:
    """Stop when the recorded answers were made on other data than the snapshot shows, saying where it differs."""
    saved = json.loads(rec.read_text()).get("data")
    if saved != fingerprint:
        diff = fingerprint_differences(saved, fingerprint) if saved else ["no data noted in the recording"]
        raise SystemExit(f"{rec.name} was recorded on other data than this snapshot ({'; '.join(diff)}): record "
                         f"those answers again with record_assistant.py on the same --data")


def add_logins(settings: Settings, seed: dict[str, Any]) -> dict[str, str]:
    """The demo logins, with throwaway passwords that only live in this process."""
    users = auth.UserStore(settings.home_dir)
    passwords = {}
    for name, u in seed["logins"].items():
        passwords[name] = secrets.token_urlsafe(16)
        users.add(name, passwords[name], u["role"], u["profiles"], professional=bool(u.get("professional")))
    return passwords


def login(app: Any, name: str, password: str) -> TestClient:
    c = TestClient(app)
    r = c.post("/api/login", json={"username": name, "password": password})
    if r.status_code != 200:
        raise SystemExit(f"login {name}: {r.status_code} {r.text}")
    return c


def check(r: Any, what: str) -> Any:
    if r.status_code != 200:
        raise SystemExit(f"{what}: {r.status_code} {r.text[:300]}")
    return r.json()


def save_seed(clinician: TestClient, seed: dict[str, Any]) -> None:
    """Care plans and notes, saved through the API so they pass the portal's own validation."""
    for pid, care in seed["care"].items():
        check(clinician.put(f"/api/profiles/{pid}/care/routine", json={"routine": care["routine"]}), f"{pid} routine")
        check(clinician.put(f"/api/profiles/{pid}/care/away", json={"away_periods": care["away_periods"]}), f"{pid} away")
        check(clinician.put(f"/api/profiles/{pid}/care/clinical", json={"clinical": care["clinical"]}), f"{pid} clinical")
    for pid, notes in seed["notes"].items():
        for n in notes:
            check(clinician.post(f"/api/profiles/{pid}/notes", json=n), f"{pid} note {n['date']}")


def blank_paths(v: Any, home: str) -> Any:
    """Empty every string that is a file path (fasl_config_path, ...), so no username or folder ships."""
    if isinstance(v, dict):
        return {k: blank_paths(x, home) for k, x in v.items()}
    if isinstance(v, list):
        return [blank_paths(x, home) for x in v]
    if isinstance(v, str) and (PATH_RE.match(v) or (home and home in v)):
        return ""
    return v


def persona_ips(settings: Settings) -> dict[str, set[str]]:
    """dataset -> addresses of its scripted devices (traffic-runner/config/devices.csv)."""
    from cmn_frontend.groundtruth import load_devices
    out: dict[str, set[str]] = {}
    for ip, d in load_devices(settings.devices_csv).items():
        out.setdefault(d.get("dataset", ""), set()).add(ip)
    return out


def only_persona_devices(path: str, body: Any, ips: dict[str, set[str]]) -> Any:
    """The device list of a source also has other machines the scripted runs saw on our test network (the
    gateway's uplink, VPN peers). They are not the persona's and name our network: only the persona's devices stay."""
    m = re.fullmatch(r"/api/sources/([^/]+)/devices", path)
    if not m or not isinstance(body, list):
        return body
    keep = ips.get(m.group(1), set())
    return [d for d in body if d.get("ip") in keep]


def file_for(path: str) -> str:
    """/api/profiles/ben/days/2026-11-08 -> profiles/ben/days/2026-11-08.json"""
    rel = path.removeprefix("/api/")
    if not re.fullmatch(r"[A-Za-z0-9_./-]+", rel) or ".." in rel:
        raise ValueError(f"unexpected path {path}")
    return rel + ".json"


def requests_for(name: str, login_seed: dict[str, Any], client: TestClient) -> list[tuple[str, int]]:
    """(path, expected status) of every GET the web app makes for this login (process/DemoPortal.md, section 3)."""
    multi = login_seed["role"] == "multi"
    pro = bool(login_seed.get("professional"))
    out: list[tuple[str, int]] = [("/api/me", 200), ("/api/config", 200), ("/api/profiles", 200),
                                  ("/api/norms", 200 if multi else 403),
                                  ("/api/wearables", 200 if multi else 403),
                                  ("/api/notify", 200 if pro else 403)]
    if pro:
        out += [("/api/sites/not-relevant", 200), ("/api/sites/help-review", 200)]
    if multi:
        out.append(("/api/sources", 200))
        out += [(f"/api/sources/{ds}/devices", 200) for ds in DATASETS.values()]
    for pid in login_seed["profiles"]:
        out += [(f"/api/profiles/{pid}", 200), (f"/api/profiles/{pid}/wearables", 200),
                (f"/api/profiles/{pid}/care/suggestions", 200)]
        tl = check(client.get(f"/api/profiles/{pid}"), f"{name} timeline {pid}")
        days = [d["date"] for d in tl.get("days", [])]
        if not days:
            raise SystemExit(f"{name}: no days for {pid} (status {tl.get('status')})")
        out += [(f"/api/profiles/{pid}/days/{d}", 200) for d in days]
        if multi:   # the care plan's Setup, Login and Clinicians (PR 97); the links only for whom may make them
            out.append((f"/api/profiles/{pid}/logins", 200))
            if check(client.get(f"/api/profiles/{pid}/logins"), f"{name} logins {pid}")["you"]["invite_kinds"]:
                out.append((f"/api/profiles/{pid}/invites", 200))
    return out


def snapshot(data: Path, out: Path, seed_path: Path = SEED, log: Callable[[str], None] = print,
             last_day: str = LAST_DAY, recordings: Path = RECORDINGS) -> dict[str, Any]:
    dropped = clean_environment()
    if dropped:
        log(f"left out of the environment: {', '.join(dropped)}")
    seed = json.loads(seed_path.read_text())
    home = str(Path.home())
    summary: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="cmn-demo-") as tmp:
        settings = build_settings(data, Path(tmp), last_day)
        passwords = add_logins(settings, seed)
        app = create_app(settings)
        ips = persona_ips(settings)
        clients = {name: login(app, name, pw) for name, pw in passwords.items()}
        save_seed(clients["demo-clinician"], seed)
        fingerprint = add_timelines(data_fingerprint(settings), clients["demo-clinician"])
        for rec in sorted(recordings.glob("*.json")):     # before anything is written to `out`
            check_recording(rec, fingerprint)
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        for name, client in clients.items():
            manifest: dict[str, Any] = {}
            for path, expected in requests_for(name, seed["logins"][name], client):
                r = client.get(path)
                if r.status_code != expected:
                    raise SystemExit(f"{name} GET {path}: {r.status_code}, expected {expected}: {r.text[:300]}")
                f = file_for(path)
                target = out / name / f
                target.parent.mkdir(parents=True, exist_ok=True)
                body = only_persona_devices(path, blank_paths(r.json(), home), ips)
                target.write_text(json.dumps(body, ensure_ascii=False))
                manifest[f"GET {path}"] = {"file": f, "status": r.status_code}
            (out / name / "manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True))
            rec = recordings / f"{name}.json"
            if rec.exists():         # the assistant's recorded answers (record_assistant.py), replayed by demoApi
                body = {k: v for k, v in json.loads(rec.read_text()).items() if k != "data"}   # checked above
                (out / name / "assistant.json").write_text(json.dumps(body, ensure_ascii=False))
            summary[name] = len(manifest)
            log(f"{name}: {len(manifest)} requests")
    logins = {name: {k: u[k] for k in ("role", "label", "sees")} | {"profiles": u["profiles"]}
              for name, u in seed["logins"].items()}
    (out / "logins.json").write_text(json.dumps(logins, indent=1, ensure_ascii=False))
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, default=Path("~/cmn-data").expanduser(),
                    help="folder with frontend_cache/, processed_parquet/ and run/ (default ~/cmn-data)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--last-day", default=LAST_DAY, help=f"last day shown (default {LAST_DAY}, the run's last day)")
    args = ap.parse_args(argv)
    snapshot(args.data.expanduser(), args.out, last_day=args.last_day)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
