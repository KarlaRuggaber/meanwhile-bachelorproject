#!/bin/bash
# Adds one phone to the gateway's WireGuard VPN and to the ingest (gateway-vpn/README.md).
# Run on the gateway as root:
#   sudo ./add-phone.sh <device> <dataset> <vpn-ip> <phone-public-key> [--dry-run]
#   e.g. sudo ./add-phone.sh alex_phone_vpn gw_alex_a 10.42.2.22 'AbC...xyz=' --dry-run
# It appends a [Peer] to /etc/wireguard/wg0.conf, applies it without dropping other phones, and adds
# an IP-only line to /etc/tapingest/devices.real.csv (the ingest reloads that file by itself).
# Only the phone's PUBLIC key is ever needed here; the private key stays on the phone.
set -euo pipefail
usage() { echo "usage: sudo $0 <device> <dataset> <vpn-ip 10.42.2.N> <phone-public-key> [--dry-run]"; exit 2; }
[ $# -ge 4 ] && [ $# -le 5 ] || usage
DEV=$1 DS=$2 IP=$3 KEY=$4 DRY=${5:-}
[ -z "$DRY" ] || [ "$DRY" = --dry-run ] || usage
WG=/etc/wireguard/wg0.conf
CSV=/etc/tapingest/devices.real.csv

[[ $DEV =~ ^[a-z0-9_]+$ ]] || { echo "device: only lowercase letters, digits and _"; exit 1; }
[[ $DS =~ ^gw_[a-z0-9_]+$ ]] || { echo "dataset must look like gw_<name>_a"; exit 1; }
if [[ $IP =~ ^10\.42\.2\.([0-9]{1,3})$ ]] && [ "${BASH_REMATCH[1]}" -ge 2 ] && [ "${BASH_REMATCH[1]}" -le 254 ]; then :; else
  echo "vpn-ip must be 10.42.2.2 to 10.42.2.254 (10.42.2.1 is the gateway)"; exit 1
fi
[[ $KEY =~ ^[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=$ ]] || { echo "not a WireGuard public key (44 characters, ends with =)"; exit 1; }
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }

grep -qE "^AllowedIPs *= *${IP//./\\.}/32" "$WG" && { echo "$IP is already used in $WG"; exit 1; }
grep -qF "$KEY" "$WG" && { echo "this key is already in $WG"; exit 1; }
grep -q "^$DEV," "$CSV" && { echo "device $DEV is already in $CSV"; exit 1; }
cut -d, -f4 "$CSV" | grep -qx "$IP" && { echo "$IP is already in $CSV"; exit 1; }

PEER=$(printf '\n[Peer]\n# %s (%s), %s\nPublicKey  = %s\nAllowedIPs = %s/32' "$DEV" "$DS" "$(date +%d.%m.%Y)" "$KEY" "$IP")
LINE="$DEV,phone,,$IP,$DS"
if [ -n "$DRY" ]; then
  echo "dry run, nothing changed. Would append to $WG:$PEER"
  echo
  echo "and to $CSV: $LINE"
  exit 0
fi

B=/root/add-phone-backup-$(date +%Y%m%d-%H%M%S)
mkdir -p "$B" && cp -a "$WG" "$CSV" "$B/"
printf '%s\n' "$PEER" >> "$WG"
wg syncconf wg0 <(wg-quick strip wg0)
echo "$LINE" >> "$CSV"
echo "added $DEV: $IP -> $DS (backup of both files in $B)"
echo "gateway public key for the phone: $(wg show wg0 public-key)"
wg show wg0 allowed-ips
