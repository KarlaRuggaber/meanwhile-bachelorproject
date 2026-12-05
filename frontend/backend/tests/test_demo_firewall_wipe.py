"""The live demo's firewall (frontend/deploy/demo-firewall) and wipe (frontend/deploy/demo-wipe), process/LiveDemo.md."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import types
from datetime import datetime
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
AP = "8c:30:66:00:00:01"
CSV = ("# study devices\ndevice,role,mac,ip,dataset\n"
       "phone_a,phone,AA:BB:CC:00:00:01,10.42.0.21,gw_a\n"
       "laptop_a,laptop,,10.42.0.22,gw_a\n"
       "vpn_a,phone,,10.42.2.21,gw_a\n")


def _wipe():
    loader = importlib.machinery.SourceFileLoader("demo_wipe", str(DEPLOY / "demo-wipe"))
    spec = importlib.util.spec_from_loader("demo_wipe", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


wipe = _wipe()


@pytest.fixture
def home(tmp_path):
    (tmp_path / "devices.csv").write_text(CSV)
    (tmp_path / "demo.env").write_text(f'DEMO_EXCLUDE_MACS="{AP}"  # the access point\nDEMO_PAGE_IFACES="eno1 wg0"\n')
    return tmp_path


# ---- demo-firewall ----

def firewall(home: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DEMO_CONF": str(home / "demo.env"), "DEMO_DEVICES_CSV": str(home / "devices.csv")}
    return subprocess.run(["bash", str(DEPLOY / "demo-firewall"), *args], capture_output=True, text=True, env=env)


def test_the_firewall_knows_the_study_devices_and_the_access_point(home):
    out = firewall(home, "print").stdout
    assert f"elements = {{ {AP}, aa:bb:cc:00:00:01 }}" in out
    assert "elements = { 10.42.0.21, 10.42.0.22, 10.42.2.21 }" in out
    assert 'iifname != "eno1" return' in out and "priority filter - 10" in out
    assert "tcp dport { 53, 80 } return" in out and 'counter drop comment "demo client to the HP"' in out
    assert "192.168.0.0/16" in out                                   # e.g. the home router behind the uplink
    assert "ip6 daddr { fc00::/7, fe80::/10 } counter drop" in out     # the same over IPv6 (review of PR 72)
    assert out.count("tcp dport 80 accept comment \"demo-live\"") == 2   # eno1 and wg0


def test_the_firewall_refuses_to_start_without_study_devices(home):
    (home / "devices.csv").write_text("device,role,mac,ip,dataset\n")
    (home / "demo.env").write_text("")
    r = firewall(home, "on")
    assert r.returncode == 1 and "no study devices" in r.stderr


# ---- demo-wipe: who and when ----

def test_study_devices_and_who_is_a_visitor(home):
    macs, ips = wipe.study_devices(home / "devices.csv", wipe.read_conf(home / "demo.env")["DEMO_EXCLUDE_MACS"])
    assert macs == {"aa:bb:cc:00:00:01", AP} and ips == {"10.42.0.21", "10.42.0.22", "10.42.2.21"}
    assert wipe.is_demo("10.42.0.150", "02:11:22:33:44:55", macs, ips)
    assert not wipe.is_demo("10.42.0.21", "", macs, ips)                  # a study phone
    assert not wipe.is_demo("10.42.0.160", "aa:bb:cc:00:00:01", macs, ips)  # the same phone, another address
    assert not wipe.is_demo("10.42.0.170", AP, macs, ips)                 # the access point
    assert not any(wipe.is_demo(ip, "", macs, ips) for ip in ("10.42.0.1", "10.42.0.255", "10.42.1.15", "10.42.2.30"))


def test_the_window_starts_before_the_first_demo_start_of_the_last_day(tmp_path):
    log = tmp_path / "sessions.log"
    log.write_text("start 1000000 x\nstop 1001000 x\nstart 1050000 x\nstop 1060000 x\nstart 1100000 x\n")
    assert wipe.demo_window(log, 1103600) == (1050000 - wipe.MARGIN_S, 1103600)   # 1000000 is over a day ago
    assert wipe.demo_window(log, 1100000 + 2 * 86400) is None            # nothing in the last 24 hours
    assert wipe.demo_window(tmp_path / "missing", 1) is None


def test_capture_files_and_partitions_in_the_window(tmp_path):
    caps, parts = tmp_path / "ready", tmp_path / "gw_unassigned"
    caps.mkdir(); parts.mkdir()
    for ms in (999_930_000, 999_950_000, 1_000_500_000, 1_001_000_000, 1_001_100_000):
        (caps / f"cap-{ms:013d}.pcap").write_bytes(b"x")
    (caps / "notes.txt").write_text("")
    start, end = 1_000_000.0, 1_001_000.0
    assert [p.name for p in wipe.captures_in(caps, start, end)] == [
        "cap-0000999950000.pcap", "cap-0001000500000.pcap", "cap-0001001000000.pcap"]   # 999950 runs into the window
    t0 = datetime.fromtimestamp(start).replace(second=0)
    for minute in (-10, -5, 0, 5, 20):
        t = t0.timestamp() + minute * 60
        (parts / f"gw_unassigned__{datetime.fromtimestamp(t).strftime('%Y%m%d_%H%M')}.parquet").write_bytes(b"x")
    got = wipe.partitions_in(parts, t0.timestamp(), t0.timestamp() + 600)
    names = [p.stem.split("__")[1] for p in got]                   # -5 ends when the window starts; 20 is after it
    assert names == [datetime.fromtimestamp(t0.timestamp() + m * 60).strftime("%Y%m%d_%H%M") for m in (0, 5)]


def test_the_keep_filter_names_only_study_devices():
    assert wipe.keep_filter({"aa:bb:cc:00:00:01"}, {"10.42.0.21", "10.42.0.22"}) == \
        "eth.addr in {aa:bb:cc:00:00:01} || ip.addr in {10.42.0.21, 10.42.0.22}"
    assert wipe.keep_filter(set(), set()) == ""


# ---- demo-wipe: the data ----

def test_feed_lines_of_visitors_in_the_window_go(tmp_path, home):
    macs, ips = wipe.study_devices(home / "devices.csv", AP)
    feed = tmp_path / "feed.ndjson"
    lines = [
        {"ts": 1500, "src": "10.42.0.150", "mac": "", "type": "dns", "value": "visitor.example"},     # goes
        {"ts": 1500, "src": "10.42.0.151", "mac": "02:00:00:00:00:01", "type": "hostname", "value": "Annas-iPhone"},
        {"ts": 1500, "src": "10.42.0.21", "mac": "", "type": "dns", "value": "study.example"},       # study phone
        {"ts": 1500, "src": "10.42.1.15", "mac": "", "type": "sni", "value": "sim.example"},         # simulated
        {"ts": 500, "src": "10.42.0.150", "mac": "", "type": "dns", "value": "before.example"},      # before
    ]
    feed.write_text("".join(json.dumps(x) + "\n" for x in lines) + "not json\n")
    assert wipe.wipe_feed(feed, 1000, 2000, macs, ips, dry=True) == 2 and len(feed.read_text().splitlines()) == 6
    assert wipe.wipe_feed(feed, 1000, 2000, macs, ips, dry=False) == 2
    left = feed.read_text()
    assert "visitor.example" not in left and "Annas-iPhone" not in left
    assert all(x in left for x in ("study.example", "sim.example", "before.example", "not json"))


def test_device_name_lines_of_visitors_go_by_their_mac(tmp_path, home):
    """Review of PR 72: DHCP's device-name lines come from 0.0.0.0, mDNS over IPv6 has no IPv4 address."""
    macs, ips = wipe.study_devices(home / "devices.csv", AP)
    feed = tmp_path / "feed.ndjson"
    visitor, leased, sim = "02:00:00:00:00:01", "02:00:00:00:00:02", "02:00:0a:2a:01:0b"
    lines = [
        {"ts": 1500, "src": "10.42.0.150", "mac": visitor, "type": "sni", "value": "instagram.com"},
        {"ts": 1400, "src": "0.0.0.0", "mac": visitor, "type": "hostname", "value": "Annas-iPhone"},
        {"ts": 1400, "src": "0.0.0.0", "mac": leased, "type": "hostname", "value": "Bens-Pixel"},   # only a lease
        {"ts": 1450, "src": "", "mac": visitor, "type": "hostname", "value": "Annas-iPhone.local"},
        {"ts": 1400, "src": "0.0.0.0", "mac": "aa:bb:cc:00:00:01", "type": "hostname", "value": "study-phone"},
        {"ts": 1400, "src": "", "mac": sim, "type": "hostname", "value": "sim-laptop.local"},          # simulated
        {"ts": 500, "src": "0.0.0.0", "mac": visitor, "type": "hostname", "value": "before-window"},
    ]
    feed.write_text("".join(json.dumps(x) + "\n" for x in lines))
    assert wipe.wipe_feed(feed, 1000, 2000, macs, ips, dry=False, visitor_macs={leased}, settle=0) == 4
    left = feed.read_text()
    assert not any(x in left for x in ("instagram.com", "Annas-iPhone", "Bens-Pixel"))
    assert all(x in left for x in ("study-phone", "sim-laptop.local", "before-window"))


def test_lines_appended_while_the_feed_is_rewritten_are_kept_and_filtered(tmp_path, home, monkeypatch):
    """Review of PR 72: tapfeed keeps appending; what lands in the old file must not be lost or left unfiltered."""
    macs, ips = wipe.study_devices(home / "devices.csv", AP)
    feed = tmp_path / "feed.ndjson"
    line = lambda src, value: json.dumps({"ts": 1500, "src": src, "mac": "", "type": "dns", "value": value}) + "\n"
    feed.write_text(line("10.42.0.150", "visitor.example") + line("10.42.0.21", "study.example"))
    writer = feed.open("a")                       # a tapfeed write that opened the file just before the replace
    monkeypatch.setattr(wipe.time, "sleep", lambda s: (writer.write(line("10.42.0.21", "late-study.example")
                                                                     + line("10.42.0.150", "late-visitor.example")),
                                                        writer.close()))
    assert wipe.wipe_feed(feed, 1000, 2000, macs, ips, dry=False) == 2
    left = feed.read_text()
    assert "study.example" in left and "late-study.example" in left
    assert "visitor.example" not in left and "late-visitor.example" not in left


def test_visitor_addresses_leave_the_address_catalog(tmp_path, home):
    macs, ips = wipe.study_devices(home / "devices.csv", AP)
    known = tmp_path / "known_ips.txt"
    known.write_text("10.42.0.150\n10.42.0.21\n10.42.1.15\n142.250.1.1\n")
    assert wipe.wipe_known_ips(known, macs, ips, dry=True) == 1 and "10.42.0.150" in known.read_text()
    assert wipe.wipe_known_ips(known, macs, ips, dry=False) == 1
    assert known.read_text() == "10.42.0.21\n10.42.1.15\n142.250.1.1\n"


def test_leases_of_non_study_devices_go(tmp_path, home):
    macs, ips = wipe.study_devices(home / "devices.csv", AP)
    leases = tmp_path / "dnsmasq.leases"
    leases.write_text(f"1 aa:bb:cc:00:00:01 10.42.0.21 phone *\n2 02:00:00:00:00:01 10.42.0.150 Annas-iPhone *\n"
                      f"3 {AP} 10.42.0.180 U7-Lite *\n")
    assert wipe.wipe_leases(leases, macs, ips, dry=False) == 1
    assert "Annas-iPhone" not in leases.read_text() and "U7-Lite" in leases.read_text()


def test_a_capture_file_keeps_only_the_study_devices_packets(tmp_path):
    cap = tmp_path / "cap-1000000000000.pcap"
    cap.write_bytes(b"original")
    os.utime(cap, (1000, 1000))
    calls = []

    def fake_tshark(cmd, **kw):
        calls.append(cmd)
        if "-w" in cmd:
            Path(cmd[cmd.index("-w") + 1]).write_bytes(b"only study packets")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="1\n", stderr="")     # one packet left

    assert wipe.wipe_capture(cap, "ip.addr in {10.42.0.21}", fake_tshark) == "rewritten"
    assert cap.read_bytes() == b"only study packets" and cap.stat().st_mtime == 1000
    assert calls[0][:3] == ["tshark", "-r", str(cap)] and "ip.addr in {10.42.0.21}" in calls[0]

    def nothing_left(cmd, **kw):
        if "-w" in cmd:
            Path(cmd[cmd.index("-w") + 1]).write_bytes(b"header")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    assert wipe.wipe_capture(cap, "ip.addr in {10.42.0.21}", nothing_left) == "deleted" and not cap.exists()


def test_main_is_a_dry_run_without_yes_and_writes_a_log_with_yes(tmp_path, home, capsys):
    for d in ("ready", "parts", "state"):
        (tmp_path / d).mkdir()
    now = 1_800_000_000.0
    (tmp_path / "state" / "sessions.log").write_text(f"start {int(now) - 3600} x\n")
    part = tmp_path / "parts" / f"gw_unassigned__{datetime.fromtimestamp(now - 1800).strftime('%Y%m%d_%H%M')}.parquet"
    part.write_bytes(b"x")
    feed = tmp_path / "feed.ndjson"
    feed.write_text(json.dumps({"ts": now - 600, "src": "10.42.0.150", "mac": "", "type": "dns", "value": "v.example"})
                    + "\n")
    args = ["--conf", str(home / "demo.env"), "--devices", str(home / "devices.csv"),
            "--captures", str(tmp_path / "ready"), "--partitions", str(tmp_path / "parts"), "--feed", str(feed),
            "--leases", str(tmp_path / "none"), "--state", str(tmp_path / "state"), "--no-services"]
    assert wipe.main(args, now=now) == 0
    out = capsys.readouterr().out
    assert "Dry run" in out and "1 would be deleted" in out and part.exists() and "v.example" in feed.read_text()
    assert wipe.main(args + ["--yes"], now=now) == 0
    assert not part.exists() and "v.example" not in feed.read_text()
    log = next((tmp_path / "state").glob("wipe-*.log")).read_text()
    assert "partitions: 1 were deleted" in log and "feed lines of demo devices: 1 were removed" in log
    assert "10.42.0.150" not in log and "v.example" not in log                # counts only


def test_a_failing_step_is_counted_and_the_others_still_run(tmp_path, home, capsys):
    """Review of PR 72: a partition that could not be deleted, or dnsmasq that did not stop, ended the run without
    wiping the feed and without a log."""
    for d in ("ready", "parts", "state"):
        (tmp_path / d).mkdir()
    now = 1_800_000_000.0
    (tmp_path / "state" / "sessions.log").write_text(f"start {int(now) - 3600} x\n")
    stuck = tmp_path / "parts" / f"gw_unassigned__{datetime.fromtimestamp(now - 1800).strftime('%Y%m%d_%H%M')}.parquet"
    stuck.mkdir()                                                   # unlink() fails on it
    feed = tmp_path / "feed.ndjson"
    feed.write_text(json.dumps({"ts": now - 600, "src": "10.42.0.150", "mac": "", "type": "dns", "value": "v.example"})
                    + "\n")
    leases = tmp_path / "leases"
    leases.write_text("2 02:00:00:00:00:01 10.42.0.150 Annas-iPhone *\n")
    calls = []

    def systemctl(cmd, **kw):
        calls.append(" ".join(cmd[1:]))
        if cmd[1:] == ["stop", "dnsmasq"]:
            raise subprocess.CalledProcessError(1, cmd)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    args = ["--conf", str(home / "demo.env"), "--devices", str(home / "devices.csv"),
            "--captures", str(tmp_path / "ready"), "--partitions", str(tmp_path / "parts"), "--feed", str(feed),
            "--leases", str(leases), "--known-ips", str(tmp_path / "none"), "--state", str(tmp_path / "state"),
            "--yes"]
    assert wipe.main(args, run=systemctl, now=now) == 1
    assert "v.example" not in feed.read_text()                        # the feed was still wiped
    assert "Annas-iPhone" in leases.read_text()                       # dnsmasq still ran: leases left alone
    assert calls == ["stop tapingest", "stop dnsmasq", "start tapingest"]
    log = next((tmp_path / "state").glob("wipe-*.log")).read_text()
    assert "errors: 2 steps failed" in log


def test_nothing_is_deleted_when_tapingest_does_not_stop(tmp_path, home, capsys):
    (tmp_path / "state").mkdir()
    now = 1_800_000_000.0
    (tmp_path / "state" / "sessions.log").write_text(f"start {int(now) - 3600} x\n")
    feed = tmp_path / "feed.ndjson"
    feed.write_text(json.dumps({"ts": now - 600, "src": "10.42.0.150", "mac": "", "type": "dns", "value": "v.example"})
                    + "\n")

    def systemctl(cmd, **kw):
        raise subprocess.CalledProcessError(5, cmd)

    args = ["--conf", str(home / "demo.env"), "--devices", str(home / "devices.csv"), "--feed", str(feed),
            "--captures", str(tmp_path / "none"), "--partitions", str(tmp_path / "none"),
            "--state", str(tmp_path / "state"), "--yes"]
    assert wipe.main(args, run=systemctl, now=now) == 1
    assert "v.example" in feed.read_text() and "nothing was deleted" in capsys.readouterr().err


def test_main_needs_a_window(tmp_path, home, capsys):
    args = ["--conf", str(home / "demo.env"), "--devices", str(home / "devices.csv"),
            "--state", str(tmp_path), "--no-services"]
    assert wipe.main(args, now=1_800_000_000.0) == 1
    assert "give the window with --from" in capsys.readouterr().err
