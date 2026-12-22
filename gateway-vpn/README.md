# Gateway VPN for phones on mobile data

These are the configuration files of the WireGuard VPN that records phones away from the study WiFi
(design and reasons: process/MobileDataVPN.md). The files match the HP
gateway. Keys and the DuckDNS token are left out and replaced by
placeholders. The real files live only on the gateway.

The VPN needs a running gateway. The basic setup is step 14 in [gateway/README.md](../gateway/README.md).

| File in this folder | Goes to on the gateway | Notes |
| --- | --- | --- |
| `wg0.conf.example` | `/etc/wireguard/wg0.conf` (600, root) | Fill in the server key and one `[Peer]` per phone. `systemctl enable --now wg-quick@wg0` |
| `tapcap@wg0.override.conf` | `/etc/systemd/system/tapcap@wg0.service.d/override.conf` | Own capture folder, starts after the tunnel. `systemctl enable --now tapcap@wg0` |
| `tapcap-vpn.tmpfiles.conf` | appended to `/etc/tmpfiles.d/tapcap.conf` | Then `systemd-tmpfiles --create`. Already part of `gateway/tapcap.tmpfiles.conf` |
| `tapfeed@wg0.override.conf` | `/etc/systemd/system/tapfeed@wg0.service.d/override.conf` | Only if the feed should also list the VPN phones' TLS names. `systemctl enable --now tapfeed@wg0` |
| `dnsmasq-vpn.conf` | `/etc/dnsmasq-vpn.conf` | DNS on the tunnel, no DHCP, in its own instance `dnsmasq@vpn`. Before the portal part (below): `/etc/dnsmasq.d/vpn.conf` of the main instance |
| `dnsmasq-vpn.default` | `/etc/default/dnsmasq.vpn` | Makes `dnsmasq@vpn` read only `/etc/dnsmasq-vpn.conf`. `systemctl enable --now dnsmasq@vpn` |
| `portal-nginx.conf` | `/etc/nginx/sites-available/cmn-portal`, linked from `sites-enabled/` | The results portal on `10.42.2.1:443` only (below) |
| `portal-nginx.override.conf` | `/etc/systemd/system/nginx.service.d/override.conf` | nginx starts after the tunnel |
| `portal-cert.service`, `portal-cert.timer` | `/etc/systemd/system/` | The portal's certificate (`tailscale cert`), weekly. `systemctl enable --now portal-cert.timer` |
| `duckdns-update` | `/usr/local/bin/duckdns-update` (755) | Sets the A record (public IPv4) and AAAA record (the HP's IPv6) |
| `duckdns.service`, `duckdns.timer` | `/etc/systemd/system/` | `systemctl enable --now duckdns.timer`, every 5 min |
| `duckdns.env.example` | `/etc/duckdns.env` (600, root) | Domain and token |
| `phone-client.conf.example` | the phone's WireGuard app | One per phone, own address and key |

Also part of the setup, but in other folders:

- Firewall: the lines marked "VPN" in [traffic-runner/gateway/nftables.conf](../traffic-runner/gateway/nftables.conf)
  (since the portal part: also TCP 443 to `10.42.2.1`).
- Ingest: `--watch /var/lib/tapcap/vpn/ready` and the three `--gateway-ip`/`--lan-net` pairs in
  [app_pcap_to_dsm5/ingest/tapingest.service](../app_pcap_to_dsm5/ingest/tapingest.service). Each
  phone's VPN address goes as an IP-only line into the gateway-local `/etc/tapingest/devices.real.csv`,
  e.g. `alex_phone_vpn,phone,,10.42.2.21,gw_alex_a`.
- Home router: a public IPv4 address (many lines have carrier-grade NAT by default, the provider can
  switch it off), a fixed local address for the gateway, and a port forward for UDP 51820 to it.
- IPv6 on the uplink (only needed if phones should also connect over IPv6): `accept-ra: true` and
  `ipv6-privacy: false` for `wlp0s20f3` in `/etc/netplan/00-installer-config.yaml`, plus an IPv6
  allow rule for UDP 51820 in the firewall of the home router.

**Adding a phone:** `add-phone.sh` does the gateway part in one step. By hand: next free address (`10.42.2.22`, …), its public key as a `[Peer]` in `wg0.conf`,
applied with `wg syncconf wg0 <(wg-quick strip wg0)`, and the line in `devices.real.csv` (the ingest
reloads it by itself). The person must agree in writing first. On an iPhone: On-Demand on for
cellular, and for Wi-Fi except the study WiFi; iCloud Private Relay off.

**Check:** `sudo wg show wg0` shows a recent handshake, new files appear in
`/var/lib/tapcap/vpn/ready`, and `journalctl -u tapingest` ingests them. The phones' DNS lookups are in
`journalctl -u dnsmasq@vpn` (before the portal part: `-u dnsmasq`).

## The results portal over the VPN

Patients open the portal at the same address as the clinicians in the tailnet,
`https://cmn-gateway.example.ts.net`, over the VPN they already have for the recording
(process/Registration.md, section 6). Clinicians stay in the tailnet. Status 21.12.2026:
**in the repository, not applied on the gateway yet.**

| Part | What it does |
| --- | --- |
| `dnsmasq@vpn` (`dnsmasq-vpn.conf`, `dnsmasq-vpn.default`) | DNS for `wg0` in its own dnsmasq instance. It answers the portal's name with `10.42.2.1` (AAAA: no data). The main instance no longer listens on `wg0`, so the LAN and `br-sim` keep the normal answer for that name (NXDOMAIN) |
| nginx (`portal-nginx.conf`, `portal-nginx.override.conf`) | HTTPS on `10.42.2.1:443` only, to v3 on `127.0.0.1:8620`. Sets `X-Forwarded-For` to the phone's address and overwrites whatever the phone sent |
| `portal-cert.service`, `.timer` | `tailscale cert` for the name (Let's Encrypt, the same certificate Tailscale Serve uses), weekly, then reloads nginx |
| Firewall | one line in the input chain: `iifname $VPN ip daddr 10.42.2.1 tcp dport 443 accept`. SSH and everything else stay closed to the VPN |
| Portal v3 | the limit on failed logins (`frontend/backend/cmn_frontend/ratelimit.py`) and uvicorn with `--proxy-headers --forwarded-allow-ips 127.0.0.1` (`frontend/deploy/docker-compose.yml`) |
| `frontend/deploy/switch-gateway.sh` | switches nginx along with Tailscale Serve: v3, or a 503 while v1 or v2 is shown (they have no limit on failed logins). The line before stays in `target.conf.prev` and goes back when `nginx -t` or the reload fails, and for v1 and v2 also when the Serve switch fails |

**Why its own dnsmasq instance.** dnsmasq is one instance for the LAN (with DHCP), `br-sim` and `wg0`. With
`localise-queries` it answers a name from its hosts entries per interface, but a client on a network where the name
has no address gets every address of the name (man page of 2.92), so the LAN would get `10.42.2.1` instead of
NXDOMAIN. A second instance on `wg0` only gives the phones their answer and leaves the main instance as it was. Both
use `bind-dynamic`, so each binds its own addresses. tapfeed reads the DNS lookups from the journal of the dnsmasq
unit, so it now follows both units (`traffic-runner/gateway/tapfeed`, step 3); otherwise the phones' lookups would be
missing from the feed.

**Why nginx and not Caddy.** nginx 1.28 is in Ubuntu's main archive (security updates); Caddy is 2.6.2 from universe.
The config says exactly what the plan asks for (`X-Forwarded-For $remote_addr`), `systemctl reload nginx` reads the
renewed certificate files, and nginx does nothing on its own, while Caddy would try to get certificates itself and
listen on port 80 unless that is switched off.

**Checked on the gateway (21.12., read-only):**

- Tailscale Serve (1.104.7) sets `X-Forwarded-For` to the tailnet address of the client and overwrites one the client
  sends (a request with `X-Forwarded-For: 203.0.113.9` arrived with the Mac's tailnet address only; seen with
  `tcpdump` on `lo`, port 8620). So tailnet logins count per address too; the count per username is left for a
  request without the header.
- The portal's name gets NXDOMAIN from dnsmasq on `10.42.0.1` and from `9.9.9.9`.
- Tailscale Serve listens on `100.64.0.1%tailscale0:443` only; nothing listens on `10.42.2.1:443`.
- nginx is not installed (candidate 1.28.3).
- `dnsmasq --test` with `dnsmasq-vpn.conf` and `nft -c` with the new `nftables.conf` pass.
- uvicorn in the container is 0.54.0, whose defaults already are `--proxy-headers` from `127.0.0.1`; the flags in
  `docker-compose.yml` make that explicit.

### Setting it up (once, outside a live run)

**On a new gateway** set up with [gateway/README.md](../gateway/README.md), do only steps 0 to 2, after step 14 of that guide. Steps 3 and 4 changed our gateway while it was running, and the guide already contains both. `hp` stands for `<user>@<gateway>`. First enter the name of your portal in `portal-nginx.conf`, `portal-cert.service` and `dnsmasq-vpn.conf`, then install the last one again on the gateway (`sudo install -m 644 dnsmasq-vpn.conf /etc/dnsmasq-vpn.conf && sudo systemctl restart dnsmasq@vpn`).

The portal comes first, so the login page is never open to the VPN without the limit. The firewall comes last, so
the VPN reaches nothing before it all works. Steps 3 and 4 are the risky ones from
MobileDataVPN.md (dnsmasq restart: 1 to 2 s without DNS on every network; firewall
reload: a typo cuts the simulated devices' internet), so not during a live run.

**0. Portal.** Deploy v3 from `main` (`frontend/deploy/deploy-gateway.sh`), which brings the limit and uvicorn's flags.

```bash
ssh hp "sudo docker inspect cmn-portal-v3 --format '{{json .Config.Cmd}}'"    # ... "--proxy-headers", ...
```

**1. Files and backup.** From the repository folder on the laptop:

```bash
ssh hp 'mkdir -p /tmp/portal-vpn'
scp gateway-vpn/dnsmasq-vpn.conf gateway-vpn/dnsmasq-vpn.default gateway-vpn/portal-nginx.conf gateway-vpn/portal-nginx.override.conf gateway-vpn/portal-cert.service gateway-vpn/portal-cert.timer traffic-runner/gateway/nftables.conf traffic-runner/gateway/tapfeed hp:/tmp/portal-vpn/
```

On the gateway (`ssh hp`):

```bash
B=/root/portal-vpn-backup-$(date +%Y%m%d); sudo mkdir -p $B && sudo cp -a /etc/nftables.conf /etc/dnsmasq.conf /etc/dnsmasq.d /usr/local/bin/tapfeed $B/
```

**2. nginx and the certificate** (safe during a run: nothing is reachable before step 4).

```bash
sudo NEEDRESTART_SUSPEND=1 apt-get install -y --no-install-recommends nginx
sudo systemctl stop nginx                                  # it started with the default site on port 80
sudo rm -f /etc/nginx/sites-enabled/default
sudo install -d -m 700 /etc/nginx/cmn-portal
echo 'proxy_pass http://127.0.0.1:8620;' | sudo tee /etc/nginx/cmn-portal/target.conf
sudo install -m 644 /tmp/portal-vpn/portal-nginx.conf /etc/nginx/sites-available/cmn-portal
sudo ln -s /etc/nginx/sites-available/cmn-portal /etc/nginx/sites-enabled/cmn-portal
sudo install -D -m 644 /tmp/portal-vpn/portal-nginx.override.conf /etc/systemd/system/nginx.service.d/override.conf
sudo install -m 644 /tmp/portal-vpn/portal-cert.service /tmp/portal-vpn/portal-cert.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start portal-cert.service                   # writes cert.pem and key.pem (nginx is stopped: no reload)
sudo ls -l /etc/nginx/cmn-portal/                          # cert.pem, key.pem (-rw-------), target.conf (and target.conf.prev after a switch)
sudo nginx -t && sudo systemctl start nginx
sudo systemctl enable --now portal-cert.timer
sudo ss -tlnp | grep nginx                                 # 10.42.2.1:443 only, no port 80
```

Check from the gateway itself (lo is allowed by the firewall), and that nginx replaces a header the client sent:

```bash
curl -sS --resolve cmn-gateway.example.ts.net:443:10.42.2.1 https://cmn-gateway.example.ts.net/api/health   # {"ok":true,...}, no certificate error
sudo timeout 8 tcpdump -i lo -A -l -n 'tcp dst port 8620' 2>/dev/null | grep -a '^X-Forwarded-For' &
sleep 2; curl -s -o /dev/null --resolve cmn-gateway.example.ts.net:443:10.42.2.1 -H 'X-Forwarded-For: 203.0.113.9' https://cmn-gateway.example.ts.net/api/health; wait
# expected: X-Forwarded-For: 10.42.2.1 (the curl's own value replaced); a request through the tailnet at the same time shows a 100.x address
```

**3. DNS** (risky, outside a live run). tapfeed first, so the feed follows both instances (the gateway's copy was the
same as the repository's before this change, checked 21.12.; a unit that doesn't exist yet adds no lines). Then the
main instance stops listening on `wg0`, and `dnsmasq@vpn` takes it over.

```bash
diff /usr/local/bin/tapfeed /tmp/portal-vpn/tapfeed            # only the journalctl line and its comment
sudo install -m 755 /tmp/portal-vpn/tapfeed /usr/local/bin/tapfeed && sudo systemctl restart tapfeed@eno1
sudo install -m 644 /tmp/portal-vpn/dnsmasq-vpn.conf /etc/dnsmasq-vpn.conf
sudo install -m 644 /tmp/portal-vpn/dnsmasq-vpn.default /etc/default/dnsmasq.vpn
dnsmasq --test --conf-file=/etc/dnsmasq-vpn.conf
sudo rm /etc/dnsmasq.d/vpn.conf                            # copy in $B/dnsmasq.d/
dnsmasq --test && sudo systemctl restart dnsmasq && sudo systemctl enable --now dnsmasq@vpn
sudo ss -ulnp | grep ':53 '                                # 10.42.2.1:53 belongs to the second dnsmasq process
dig +short cmn-gateway.example.ts.net @10.42.2.1        # 10.42.2.1
dig cmn-gateway.example.ts.net AAAA @10.42.2.1 | grep -E 'status|ANSWER:'   # NOERROR, ANSWER: 0
dig cmn-gateway.example.ts.net @10.42.0.1 | grep status   # NXDOMAIN, as before
dig +short www.nzz.ch @10.42.2.1                            # everything else still resolves for the phones
sudo tail -n 50 /var/lib/tapcap/meta/feed.ndjson | grep -c '"value":"www.nzz.ch"'   # not 0: dnsmasq@vpn's lookups reach the feed
```

**4. Firewall** (risky, outside a live run). The repository's file differs from the gateway's only in the header
comment and the new line (checked 21.12.); look at the diff first.

```bash
diff /etc/nftables.conf /tmp/portal-vpn/nftables.conf
sudo nft -c -f /tmp/portal-vpn/nftables.conf && sudo install -m 644 /tmp/portal-vpn/nftables.conf /etc/nftables.conf && sudo systemctl restart nftables
sudo nft list chain inet filter input | grep wg0           # 53 (udp, tcp), ping, and 443 to 10.42.2.1, nothing else
rm -r /tmp/portal-vpn
```

**5. Checks** (Registration.md section 7, "Gateway, by hand once"):

- A phone in the VPN (mobile data, WiFi off) opens `https://cmn-gateway.example.ts.net` with a valid certificate,
  and logging in works.
- From that phone nothing else on `10.42.2.1` answers (for example SSH to it from a terminal app times out).
- A laptop on the study WiFi without Tailscale gets the normal answer: `dig cmn-gateway.example.ts.net` gives
  NXDOMAIN.
- Ten wrong passwords on the phone give "Too many failed attempts. Please try again in 15 minutes."; a clinician in
  the tailnet logs in at the same time without waiting. (The phone then waits 15 minutes.)
- A capture of a portal visit: open the portal on the phone for a few minutes. `journalctl -u tapingest` counts the
  packets to `10.42.2.1:443` as `gateway_service`; the next day record shows no use in that time, and the portal's
  name is not among the sites.
- `systemctl list-timers portal-cert.timer` shows the next run.

### Rollback

```bash
B=/root/portal-vpn-backup-<date>
sudo cp -a $B/nftables.conf /etc/nftables.conf && sudo systemctl restart nftables      # port 443 closed to the VPN
sudo systemctl disable --now dnsmasq@vpn
sudo cp -a $B/dnsmasq.d/vpn.conf /etc/dnsmasq.d/vpn.conf && sudo systemctl restart dnsmasq   # the main instance serves wg0 again
sudo systemctl disable --now portal-cert.timer nginx
```

tapfeed can stay: it only adds the lines of `dnsmasq@vpn`, which has none once it is stopped. `switch-gateway.sh`
still writes `/etc/nginx/cmn-portal/target.conf` while nginx is stopped, but reloads nothing.

The portal's limit and uvicorn's flags can stay: without the proxy they change nothing for the tailnet. To remove
nginx as well: `sudo apt-get remove nginx`, then delete `/etc/nginx/cmn-portal`,
`/etc/systemd/system/nginx.service.d`, the two `portal-cert` units and `/etc/dnsmasq-vpn.conf`,
`/etc/default/dnsmasq.vpn`.
