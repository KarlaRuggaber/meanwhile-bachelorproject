"""The limit on failed logins (ratelimit.py, process/Registration.md 3.3 and 7, "Login limit").

The portal sits behind Tailscale Serve (tailnet) and nginx (study VPN), so every request comes from 127.0.0.1. With
X-Forwarded-For the limit counts per address, without it per username, and a request with the header never lands in
the per-username count. The last part checks the gateway side: uvicorn's flags, the nginx site for the VPN and
switch-gateway.sh, which points the VPN at v3 only.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from cmn_frontend import auth, ratelimit
from cmn_frontend.api import create_app
from cmn_frontend.settings import REPO_ROOT, Settings

N = ratelimit.MAX_FAILURES
PHONE_A, PHONE_B = "10.42.2.21", "10.42.2.22"
TAILNET = "100.64.0.10"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def settings(tmp: Path) -> Settings:
    app_dir = REPO_ROOT / "app_pcap_to_dsm5" / "app"
    return Settings(data_dir=tmp, processed_dir=tmp / "processed_parquet", run_dir=tmp / "run", cache_dir=tmp / "cache",
                    daily_tables=tmp / "eval", app_dir=app_dir, fasl_config=app_dir / "fasl_config.json",
                    devices_csv=tmp / "devices.csv", web_dist=tmp / "no-dist")


@pytest.fixture
def portal(tmp_path):
    s = settings(tmp_path)
    users = auth.UserStore(s.home_dir)
    users.add("doc", "pw-doc", "multi", ["*"], professional=True)
    users.add("anna", "pw-anna", "single", ["anna"])
    clock = Clock()
    app = create_app(s)
    app.state.failure_limit = ratelimit.FailureLimit(clock=clock)
    return TestClient(app), clock, app.state.failure_limit


def login(c: TestClient, user: str, pw: str, via: str | None = None) -> int:
    headers = {"X-Forwarded-For": via} if via else {}
    return c.post("/api/login", json={"username": user, "password": pw}, headers=headers).status_code


def fail(c: TestClient, user: str, times: int, via: str | None = None) -> None:
    for _ in range(times):
        assert login(c, user, "wrong", via) == 401


# ---- through the VPN proxy: per address ----

def test_failures_from_one_phone_slow_down_only_that_phone(portal):
    c, _, _ = portal
    fail(c, "doc", N, via=PHONE_A)
    r = c.post("/api/login", json={"username": "doc", "password": "pw-doc"}, headers={"X-Forwarded-For": PHONE_A})
    assert r.status_code == 429                      # refused before the password is checked, even the right one
    assert "try again in 15 minutes" in r.json()["detail"]
    assert 0 < int(r.headers["Retry-After"]) <= ratelimit.WINDOW_SECONDS
    assert login(c, "anna", "pw-anna", via=PHONE_A) == 429     # the whole address waits, not only one username
    assert login(c, "doc", "pw-doc", via=PHONE_B) == 200       # another phone
    assert login(c, "doc", "pw-doc", via=TAILNET) == 200       # a clinician through Tailscale Serve
    assert login(c, "doc", "pw-doc") == 200                    # and the per-username count without the header


def test_a_request_with_the_header_never_counts_per_username(portal):
    c, _, limit = portal
    for i in range(3):                                # three phones guess doc's password up to the limit
        fail(c, "doc", N, via=f"10.42.2.{30 + i}")
    assert sorted(limit.keys()) == ["addr:10.42.2.30", "addr:10.42.2.31", "addr:10.42.2.32"]
    assert login(c, "doc", "pw-doc") == 200          # without the header doc is not slowed down
    assert login(c, "doc", "pw-doc", via=PHONE_A) == 200


def test_the_last_address_in_the_header_counts():
    """nginx and Serve overwrite the header, so it holds one address. Should a list arrive, the last entry is the one
    the proxy in front of the portal wrote; what a client put in front of it does not choose the key."""
    def key(value: str | None) -> str:
        scope = {"type": "http", "headers": [(b"x-forwarded-for", value.encode())] if value is not None else []}
        return ratelimit.limit_key(ratelimit.Request(scope), "doc")
    assert key(PHONE_A) == f"addr:{PHONE_A}"
    assert key(f"203.0.113.9, {PHONE_A}") == key(f"198.51.100.7,{PHONE_A}") == f"addr:{PHONE_A}"
    assert key(None) == key("") == key("  ") == "name:doc"


# ---- through Tailscale Serve without the header: per username ----

def test_without_the_header_the_count_is_per_username(portal):
    c, _, limit = portal
    fail(c, "doc", N)
    assert limit.keys() == ["name:doc"]
    assert login(c, "doc", "pw-doc") == 429
    assert login(c, " doc ", "pw-doc") == 429         # the same username as the login reads it
    assert login(c, "anna", "pw-anna") == 200        # two tailnet users don't slow each other down
    assert login(c, "doc", "pw-doc", via=PHONE_A) == 200    # an address has its own count


def test_unknown_usernames_count_the_same(portal):
    c, _, _ = portal
    fail(c, "nobody", N)
    assert login(c, "nobody", "x") == 429
    fail(c, "nobody-else", 1)                         # 401, not 429: its own count


# ---- the window ----

def test_waiting_helps_and_a_success_does_not_clear_the_count(portal):
    c, clock, _ = portal
    first = clock.now
    for _ in range(N - 1):                                     # one failure every 10 seconds
        fail(c, "doc", 1, via=PHONE_A)
        clock.now += 10
    assert login(c, "doc", "pw-doc", via=PHONE_A) == 200       # the right password still works below the limit
    fail(c, "doc", 1, via=PHONE_A)                             # the success did not clear the earlier failures
    assert login(c, "doc", "pw-doc", via=PHONE_A) == 429
    clock.now = first + ratelimit.WINDOW_SECONDS - 1
    assert login(c, "doc", "pw-doc", via=PHONE_A) == 429       # a refused attempt does not count ...
    clock.now = first + ratelimit.WINDOW_SECONDS
    assert login(c, "doc", "pw-doc", via=PHONE_A) == 200       # ... so the oldest failure leaving the window is enough
    assert login(c, "doc", "wrong", via=PHONE_A) == 401
    r = c.post("/api/login", json={"username": "doc", "password": "pw-doc"}, headers={"X-Forwarded-For": PHONE_A})
    assert r.status_code == 429 and r.headers["Retry-After"] == "10"   # until the second failure leaves the window


def fail_once(limit: ratelimit.FailureLimit, key: str) -> None:
    with limit.attempt(key) as attempt:
        attempt.failed()


def refused(limit: ratelimit.FailureLimit, key: str) -> ratelimit.HTTPException:
    with pytest.raises(ratelimit.HTTPException) as e:
        with limit.attempt(key):
            pytest.fail("the attempt should have been refused")
    return e.value


def test_retry_after_counts_down_to_the_oldest_failure():
    clock = Clock()
    limit = ratelimit.FailureLimit(max_failures=3, window=600, clock=clock)
    for _ in range(3):
        fail_once(limit, "k")
        clock.now += 100
    assert limit.wait_seconds("k") == 600 - 300
    e = refused(limit, "k")
    assert e.status_code == 429 and e.headers == {"Retry-After": "300"}
    assert "5 minutes" in e.detail
    clock.now += 299.5
    assert limit.wait_seconds("k") == 1 and "1 minute." in refused(limit, "k").detail
    clock.now += 0.5
    assert limit.wait_seconds("k") == 0
    with limit.attempt("k"):
        pass


def test_a_success_or_an_error_gives_the_slot_back():
    limit = ratelimit.FailureLimit(max_failures=2, window=600, clock=Clock())
    fail_once(limit, "k")
    with limit.attempt("k"):
        assert limit.wait_seconds("k") > 0                 # while it runs, the attempt holds the second slot
    assert limit.wait_seconds("k") == 0                    # a success gives it back
    with pytest.raises(RuntimeError):
        with limit.attempt("k"):
            raise RuntimeError("users.json cannot be read")  # an error is no wrong password
    assert limit.wait_seconds("k") == 0 and limit.keys() == ["k"]
    fail_once(limit, "k")
    assert refused(limit, "k").status_code == 429


def test_a_double_click_with_the_right_password_is_told_to_wait_a_moment():
    """Alex's second review of PR 93: with 9 failures, the first click holds the last slot while it checks the right
    password. The second click is refused, but with a short wait, not the 15 minutes that only real failures set."""
    clock = Clock()
    limit = ratelimit.FailureLimit(max_failures=10, window=900, clock=clock)
    for _ in range(9):
        fail_once(limit, "k")
    with limit.attempt("k"):                             # the first click, still checking the password
        e = refused(limit, "k")                          # the second click
        assert e.headers == {"Retry-After": "1"} and "in a moment" in e.detail
        assert limit.wait_seconds("k") == 1
    assert limit.wait_seconds("k") == 0                  # the first click logged in, so the second may try again
    with limit.attempt("k") as attempt:                  # had it been wrong, the key would be full of failures
        attempt.failed()
    e = refused(limit, "k")
    assert e.headers == {"Retry-After": "900"} and "15 minutes" in e.detail


def test_attempts_hold_their_slot_while_they_run():
    """The race from the review, without HTTP: attempts that are all still checking their password when the next
    ones arrive. Only max_failures of them get a slot; the rest are refused at once."""
    limit = ratelimit.FailureLimit(max_failures=10, window=600)
    started, release = threading.Barrier(31), threading.Event()
    results: list[str] = []

    def guess() -> None:
        try:
            with limit.attempt("k") as attempt:
                results.append("in")
                started.wait()                     # every attempt that got in waits here ...
                release.wait()
                attempt.failed()
        except ratelimit.HTTPException:
            results.append("refused")
            started.wait()

    threads = [threading.Thread(target=guess) for _ in range(30)]
    for th in threads:
        th.start()
    started.wait()                                 # ... until all 30 have either a slot or a refusal
    release.set()
    for th in threads:
        th.join()
    assert sorted(results) == ["in"] * 10 + ["refused"] * 20
    assert len(limit._failures["k"]) == 10


def test_failures_at_the_same_moment_all_count():
    limit = ratelimit.FailureLimit(max_failures=1000, window=600)
    threads = [threading.Thread(target=lambda: [fail_once(limit, "k") for _ in range(50)]) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(limit._failures["k"]) == 400


def test_the_number_of_keys_is_bounded():
    clock = Clock()
    limit = ratelimit.FailureLimit(max_failures=2, window=600, clock=clock, max_keys=3)
    for k in ("a", "b", "c"):
        fail_once(limit, k)
    clock.now += 700                                  # a and b and c are old now
    fail_once(limit, "d")
    assert limit.keys() == ["d"]
    for k in ("e", "f"):
        fail_once(limit, k)
    fail_once(limit, "g")                             # full with keys in the window: the one that tried longest ago goes
    assert limit.keys() == ["e", "f", "g"]


def test_a_key_that_keeps_failing_is_not_the_one_forgotten():
    """Alex on PR 93: forgetting the key added first would clear the most persistent one. Each attempt moves its key
    to the end, so the key forgotten is the one that tried longest ago."""
    clock = Clock()
    limit = ratelimit.FailureLimit(max_failures=5, window=600, clock=clock, max_keys=3)
    for k in ("guesser", "b", "c"):
        fail_once(limit, k)
        clock.now += 1
    fail_once(limit, "guesser")                       # keeps going
    fail_once(limit, "d")                             # full: b goes, not the guesser
    assert limit.keys() == ["c", "guesser", "d"]
    assert limit.wait_seconds("guesser") == 0 and len(limit._failures["guesser"]) == 2   # its count is still there


# ---- a real uvicorn with the gateway's flags ----

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def running(app):
    """The app in a real uvicorn with the flags from docker-compose.yml; yields the login URL."""
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, proxy_headers=True,
                                           forwarded_allow_ips="127.0.0.1", log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}/api/login"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def test_real_uvicorn_with_proxy_headers_keeps_the_header(tmp_path):
    """The flags from docker-compose.yml: uvicorn takes the client address from X-Forwarded-For for its logs and
    request.client, and leaves the header in place, so the limit still sees it."""
    s = settings(tmp_path)
    auth.UserStore(s.home_dir).add("doc", "pw-doc", "multi", ["*"])
    app = create_app(s)
    seen: list[tuple[str, str | None]] = []

    @app.middleware("http")
    async def record(request, call_next):
        seen.append((request.client.host, request.headers.get("x-forwarded-for")))
        return await call_next(request)

    with running(app) as url, httpx.Client() as h:
        for _ in range(N):
            assert h.post(url, json={"username": "doc", "password": "wrong"},
                          headers={"X-Forwarded-For": PHONE_A}).status_code == 401
        assert h.post(url, json={"username": "doc", "password": "pw-doc"},
                      headers={"X-Forwarded-For": PHONE_A}).status_code == 429
        assert h.post(url, json={"username": "doc", "password": "pw-doc"},
                      headers={"X-Forwarded-For": PHONE_B}).status_code == 200
        assert h.post(url, json={"username": "doc", "password": "pw-doc"}).status_code == 200
    assert seen[0] == (PHONE_A, PHONE_A) and seen[-2] == (PHONE_B, PHONE_B) and seen[-1] == ("127.0.0.1", None)


def test_attempts_at_the_same_moment_get_no_more_than_the_limit(tmp_path):
    """Alex on PR 93: with the check before scrypt and the count after, every attempt in the thread pool at that
    moment saw a count of 0 (one phone over HTTP/2 through nginx: about 40 at once). Now an attempt takes its slot
    under the lock, so 30 wrong passwords sent together give 10 refusals for the password and 20 for the limit."""
    s = settings(tmp_path)
    auth.UserStore(s.home_dir).add("doc", "pw-doc", "multi", ["*"])
    app = create_app(s)
    ready = threading.Barrier(30)
    codes: list[int] = []

    def guess(url: str) -> None:
        with httpx.Client(timeout=30) as h:
            ready.wait()
            codes.append(h.post(url, json={"username": "doc", "password": "wrong"},
                                headers={"X-Forwarded-For": PHONE_A}).status_code)

    with running(app) as url:
        threads = [threading.Thread(target=guess, args=(url,)) for _ in range(30)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        with httpx.Client() as h:
            assert h.post(url, json={"username": "doc", "password": "pw-doc"},
                          headers={"X-Forwarded-For": PHONE_A}).status_code == 429
    assert sorted(codes) == [401] * N + [429] * (30 - N)


# ---- the gateway's configuration ----

def test_the_portal_container_runs_uvicorn_with_proxy_headers():
    compose = (REPO_ROOT / "frontend" / "deploy" / "docker-compose.yml").read_text()
    command = re.search(r"^\s*command:\s*(\[.*\])\s*$", compose, re.M).group(1)
    assert '"--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"' in command
    assert '"--host", "127.0.0.1"' in command


def test_the_vpn_proxy_overwrites_the_header_and_listens_on_the_tunnel_only():
    conf = (REPO_ROOT / "gateway-vpn" / "portal-nginx.conf").read_text()
    lines = [ln.split("#", 1)[0].strip() for ln in conf.splitlines()]
    lines = [ln for ln in lines if ln]
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in lines
    assert "proxy_add_x_forwarded_for" not in " ".join(lines)    # adding to the client's header would let it choose
    assert [ln for ln in lines if ln.startswith("listen ")] == ["listen 10.42.2.1:443 ssl;"]
    for header in ("Tailscale-User-Login", "Tailscale-User-Name", "Tailscale-User-Profile-Pic", "Forwarded"):
        assert f'proxy_set_header {header} "";' in lines          # nothing that only Serve may set
    assert "include /etc/nginx/cmn-portal/target.conf;" in lines  # the port switch-gateway.sh writes


# ---- switch-gateway.sh: the VPN side only ever shows v3 ----

FAKE_SSH = """#!/usr/bin/env bash
# stands in for ssh in switch-gateway.sh: logs the remote command and answers like the gateway. The commands on the
# VPN proxy's files run for real, without sudo and with /etc/nginx/cmn-portal in $FAKE_ETC, against the fake nginx
# and systemctl next to this script.
cmd="${@: -1}"
printf '%s\\n' "$cmd" >> "$FAKE_LOG"
case "$cmd" in
  *"curl -fsS http://127.0.0.1:"*) echo '{"ok": true, "problems": []}' ;;
  "sudo test -f "*)
    case "$FAKE_VPN" in 1) exit 0 ;; 0) exit 1 ;; *) exit 255 ;; esac ;;
  *"tailscale serve --bg"*) [ "$FAKE_SERVE" != fail ] ;;
  *"/etc/nginx/cmn-portal/"*)
    cmd="${cmd//sudo /}"
    exec bash -c "${cmd//\\/etc\\/nginx\\/cmn-portal/$FAKE_ETC}" ;;
  "systemctl is-active --quiet nginx") [ "$FAKE_NGINX" = active ] ;;
esac
"""

FAKE_NGINX = """#!/usr/bin/env bash
[ "$FAKE_NGINX_TEST" != fail ]
"""

# a running nginx reloads what target.conf says at that moment; a stopped one is left alone (try-reload-or-restart)
FAKE_SYSTEMCTL = """#!/usr/bin/env bash
[ "$1" = try-reload-or-restart ] || exit 0
[ "$FAKE_RELOAD" != fail ] || exit 1
[ "$FAKE_NGINX" != active ] || cat "$FAKE_ETC/target.conf" >> "$FAKE_ETC/loaded"
"""

V3_LINE, CLOSED = "proxy_pass http://127.0.0.1:8620;", "return 503;"


def switch(tmp_path, *args: str, vpn: str = "1", nginx: str = "active", before: str = V3_LINE,
           **fail: str) -> tuple[int, list[str], str]:
    """switch-gateway.sh with a fake ssh. vpn: 1 set up, 0 not set up, anything else: ssh fails on that check.
    before: the line in target.conf. fail: nginx_test, reload or serve="fail"."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, text in (("ssh", FAKE_SSH), ("nginx", FAKE_NGINX), ("systemctl", FAKE_SYSTEMCTL)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    etc = tmp_path / "cmn-portal"
    etc.mkdir(exist_ok=True)
    (etc / "target.conf").write_text(before + "\n")
    (etc / "loaded").unlink(missing_ok=True)
    log = tmp_path / "ssh.log"
    log.write_text("")
    env = {**os.environ, "GW_HOST": "100.64.0.1", "GW_USER": "youruser", "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_LOG": str(log), "FAKE_VPN": vpn,
           "FAKE_NGINX": nginx, "FAKE_ETC": str(etc), **{f"FAKE_{k.upper()}": v for k, v in fail.items()}}
    script = REPO_ROOT / "frontend" / "deploy" / "switch-gateway.sh"
    r = subprocess.run(["bash", str(script), *args], env=env, capture_output=True, text=True, timeout=60)
    return r.returncode, log.read_text().splitlines(), r.stdout + r.stderr


def vpn_file(tmp_path) -> str:
    """The line in target.conf after the switch."""
    return (tmp_path / "cmn-portal" / "target.conf").read_text().strip()


def loaded(tmp_path) -> list[str]:
    """The lines nginx loaded, one per reload."""
    f = tmp_path / "cmn-portal" / "loaded"
    return f.read_text().splitlines() if f.exists() else []


def vpn_writes(cmds: list[str]) -> list[str]:
    return [c for c in cmds if "/etc/nginx/cmn-portal/target.conf" in c and "tee" in c]


def first(cmds: list[str], text: str) -> int:
    return next(i for i, c in enumerate(cmds) if text in c)


@pytest.mark.parametrize("version, line", [("v3", V3_LINE), ("v2", CLOSED), ("v1", CLOSED)])
def test_switching_points_the_vpn_at_v3_only(tmp_path, version, line):
    rc, cmds, out = switch(tmp_path, version, before=CLOSED if version == "v3" else V3_LINE)
    assert rc == 0, out
    [vpn] = vpn_writes(cmds)
    assert f"printf '%s\\n' '{line}' | sudo tee /etc/nginx/cmn-portal/target.conf" in vpn
    assert "nginx -t" in vpn and "systemctl try-reload-or-restart nginx" in vpn
    assert vpn_file(tmp_path) == line and loaded(tmp_path) == [line]
    # before the tailnet URL moves, so a failure there switches nothing, and before the others are stopped
    assert cmds.index(vpn) < first(cmds, "tailscale serve --bg") < first(cmds, "docker stop")


def test_with_keep_the_vpn_stays_on_v3(tmp_path):
    """Alex on PR 93: v2 --keep leaves v3 running, so the phones keep it instead of a 503."""
    rc, cmds, out = switch(tmp_path, "v2", "--keep")
    assert rc == 0, out
    assert not vpn_writes(cmds) and "VPN URL unchanged" in out
    assert vpn_file(tmp_path) == V3_LINE and loaded(tmp_path) == []
    rc, cmds, out = switch(tmp_path, "v3", "--keep", before=CLOSED)
    assert rc == 0 and len(vpn_writes(cmds)) == 1 and vpn_file(tmp_path) == V3_LINE


@pytest.mark.parametrize("failing", ["nginx_test", "reload"])
def test_a_failed_nginx_check_puts_the_line_back(tmp_path, failing):
    """Alex's second review of PR 93: tee wrote the new line before nginx -t, and a failed check left it there for
    the next reload (the weekly certificate renewal). The line before goes back in place, and nothing else switches."""
    rc, cmds, out = switch(tmp_path, "v2", **{failing: "fail"})
    assert rc == 1 and "the line before is back" in out and "nothing else switched" in out
    assert vpn_file(tmp_path) == V3_LINE and loaded(tmp_path) == []
    assert not [c for c in cmds if "tailscale serve --bg" in c or "docker stop" in c]


@pytest.mark.parametrize("version, before, after", [("v2", V3_LINE, V3_LINE), ("v1", V3_LINE, V3_LINE),
                                                    ("v1", CLOSED, CLOSED), ("v3", CLOSED, V3_LINE)])
def test_a_failed_tailnet_switch_puts_the_vpn_back(tmp_path, version, before, after):
    """Alex's second review of PR 93: the VPN switches first, so when tailscale serve fails after it has gone to the
    503, the phones would wait for the next switch although v3 still runs. It goes back to the line it had (the 503,
    when v3 was already stopped). Switching to v3, the VPN stays on v3: it runs and answered."""
    rc, cmds, out = switch(tmp_path, version, before=before, serve="fail")
    assert rc == 1 and "the tailnet URL could not be switched" in out
    assert vpn_file(tmp_path) == after
    assert loaded(tmp_path)[-1] == after
    assert not [c for c in cmds if "docker stop" in c]


def test_switching_without_the_vpn_proxy_leaves_nginx_alone(tmp_path):
    rc, cmds, out = switch(tmp_path, "v3", vpn="0")
    assert rc == 0, out
    assert not [c for c in cmds if "tee" in c or "nginx -t" in c or "reload" in c]
    assert any("tailscale serve --bg 8620" in c for c in cmds)       # the tailnet side is switched as before


def test_a_failed_ssh_check_switches_nothing(tmp_path):
    """Alex on PR 93: ssh dropping during the check used to read as "not set up" and skip the VPN side."""
    rc, cmds, out = switch(tmp_path, "v2", vpn="ssh-fails")
    assert rc == 1 and "could not check the VPN proxy" in out and "nothing switched" in out
    assert not [c for c in cmds if "tailscale serve --bg" in c or "docker stop" in c or "tee" in c]
    assert vpn_file(tmp_path) == V3_LINE


def test_after_the_rollback_nginx_is_not_reloaded(tmp_path):
    """Alex on PR 93: after the rollback nginx is stopped but target.conf stays. The switch writes the file for the
    next start, reloads nothing (try-reload-or-restart leaves a stopped nginx alone) and goes on."""
    rc, cmds, out = switch(tmp_path, "v2", nginx="inactive")
    assert rc == 0, out
    [vpn] = vpn_writes(cmds)
    assert "systemctl reload nginx" not in vpn and "try-reload-or-restart" in vpn
    assert vpn_file(tmp_path) == CLOSED and loaded(tmp_path) == []
    assert "nginx is not running" in out
    assert any("docker stop" in c for c in cmds)
