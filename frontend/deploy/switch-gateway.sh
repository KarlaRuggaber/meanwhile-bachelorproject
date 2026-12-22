#!/usr/bin/env bash
# Choose which portal the tailnet URL (https://cmn-gateway.<tailnet>.ts.net) shows, and stop the other
# one to free its memory. Stopped containers stay stopped after a reboot ("unless-stopped") and keep
# their image, data and logins, so switching back is one command.
# The same URL in the study VPN (nginx on 10.42.2.1, gateway-vpn/README.md) only ever shows v3, since v1 and v2
# have no limit on failed logins. Switching to v1 or v2 stops v3 and closes the portal for the phones (a 503);
# with --keep v3 keeps running, and the VPN stays on it.
#   frontend/deploy/switch-gateway.sh v3            # show v3 (+ dictation), stop v1 and v2
#   frontend/deploy/switch-gateway.sh v2            # show v2 (+ dictation), stop v1 and v3
#   frontend/deploy/switch-gateway.sh v1            # show v1 (screenshots), stop v2, v3 and dictation
#   frontend/deploy/switch-gateway.sh v2 --keep     # show v2, leave the others running
#   frontend/deploy/switch-gateway.sh status
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

VPN_TARGET=/etc/nginx/cmn-portal/target.conf   # included by gateway-vpn/portal-nginx.conf
vpn_changed=""

status() {
  gw 'sudo docker ps -a --filter name=cmn- --format "{{.Names}}: {{.Status}}"; sudo tailscale serve status 2>/dev/null | sed -n 1,3p'
  gw "echo \"VPN (nginx on 10.42.2.1): \$(sudo cat $VPN_TARGET 2>/dev/null || echo 'not set up')\""
}

# Put a line into $VPN_TARGET on the gateway (with --back: the line it had before), check the whole nginx config and
# reload. nginx -t can only check the file where the site includes it, so the line before is kept in
# $VPN_TARGET.prev and goes back in place when the check or the reload fails: the file never keeps a target nginx did
# not take, which the next reload (portal-cert.service, weekly) would pick up.
vpn_write() {
  local put
  if [ "$1" = --back ]; then
    put="sudo cp -p $VPN_TARGET.prev $VPN_TARGET"
  else
    put="sudo cp -p $VPN_TARGET $VPN_TARGET.prev && printf '%s\n' '$1' | sudo tee $VPN_TARGET >/dev/null"
  fi
  gw "$put && { sudo nginx -t -q && sudo systemctl try-reload-or-restart nginx || { sudo cp -p $VPN_TARGET.prev $VPN_TARGET; exit 1; }; }"
}

# Point the VPN side at v3, or at a 503 when v1 or v2 is shown without --keep. Runs before the tailnet URL moves, so
# a failure here switches nothing. Skipped while nginx is not set up on the gateway. While nginx is stopped (after the
# rollback in gateway-vpn/README.md) it still writes the file, for nginx's next start, and reloads nothing.
vpn_switch() {
  local line rc=0
  if [ "$1" = v3 ]; then
    line="proxy_pass http://127.0.0.1:$PORTAL_PORT;"
  elif [ "$keep" = "--keep" ]; then
    echo "== VPN URL unchanged (--keep stops nothing, so v3 stays where it was)"
    return 0
  else
    line="return 503;"
  fi
  gw "sudo test -f $VPN_TARGET && command -v nginx >/dev/null" || rc=$?
  case $rc in
    0) ;;
    1) echo "== VPN proxy not set up on the gateway, skipped"; return 0 ;;
    *) echo "could not check the VPN proxy on the gateway (ssh exit $rc); nothing switched" >&2; exit 1 ;;
  esac
  echo "== VPN URL -> $line"
  vpn_write "$line" || {
    echo "the VPN proxy could not be switched (nginx -t or the reload failed and the line before is back, or ssh" \
         "failed); nothing else switched" >&2
    exit 1
  }
  vpn_changed=1
  gw "systemctl is-active --quiet nginx" || echo "   nginx is not running: written for its next start, nothing reloaded"
}

target="${1:-status}"
keep="${2:-}"
case "$target" in
  v1) port=8600; start="cmn-portal"; other="cmn-portal-v2 cmn-portal-v3 cmn-whisper" ;;
  v2) port=$V2_PORT; start="cmn-portal-v2 cmn-whisper"; other="cmn-portal cmn-portal-v3" ;;
  v3) port=$PORTAL_PORT; start="cmn-portal-v3 cmn-whisper"; other="cmn-portal cmn-portal-v2" ;;
  status) status; exit 0 ;;
  *) echo "usage: $0 v1|v2|v3 [--keep] | status" >&2; exit 2 ;;
esac

echo "== start $start"
gw "sudo docker start $start >/dev/null"
for i in $(seq 1 30); do
  gw "curl -fsS http://127.0.0.1:$port/api/health >/dev/null" 2>/dev/null && break
  sleep 2
done
health=$(gw "curl -fsS http://127.0.0.1:$port/api/health") || { echo "$target does not answer on $port; nothing switched" >&2; exit 1; }
# v3 answers 200 while one of its files cannot be read and lists each in "problems" (users.json: nobody can log in;
# profiles.json: every person page fails). v1 and v2 send no "problems". An answer that cannot be read stops too.
problems=$(printf '%s' "$health" | python3 -c 'import json, sys
try:
    found = json.load(sys.stdin).get("problems") or []
except Exception as e:
    sys.exit(f"{type(e).__name__}: {e}")
print("\n".join(found))' 2>&1) || {
  echo "$target answers on $port, but its health answer could not be read ($problems):" >&2
  printf '%s\n' "$health" >&2
  echo "nothing switched" >&2
  exit 1
}
if [ -n "$problems" ]; then
  echo "$target answers on $port, but:" >&2
  printf '%s\n' "$problems" | sed 's/^/  /' >&2
  echo "nothing switched" >&2
  exit 1
fi
vpn_switch "$target"
echo "== tailnet URL -> 127.0.0.1:$port"
gw "sudo tailscale serve --bg $port >/dev/null" || {
  rc=$?
  echo "the tailnet URL could not be switched (exit $rc), so it shows what it showed before; nothing stopped" >&2
  # v1 and v2 have just put the VPN on a 503. v3 is not stopped yet, so the VPN goes back to the line it had (for v3
  # the VPN stays on it: v3 runs and answered above).
  if [ -n "$vpn_changed" ] && [ "$target" != v3 ]; then
    echo "== VPN URL back to the line before" >&2
    vpn_write --back || echo "the VPN proxy could not be put back: see $VPN_TARGET and $VPN_TARGET.prev" >&2
  fi
  exit 1
}
if [ "$keep" != "--keep" ]; then
  echo "== stop $other (back with: $0 <version>)"
  gw "sudo docker stop $other >/dev/null 2>&1 || true"
fi
status
