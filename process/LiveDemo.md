# Live demo after the presentation: visitors see their own traffic as it happens

**Presentation: Tuesday 08.12.2026, 15:00**, the demo right after it. The rehearsal (§6) has to happen before, at
the latest on Monday 07.12.

Status 04.12.: **the live view (`demo-live`, §4) is built, installed on the HP (stopped) and tested live** with
Karla's and Thierry's phones over the VPN (§4.3). The demo firewall (§3) and the wipe script (§5) are built too, and
the "Meanwhile Demo" WiFi is set up in UniFi, paused until the rehearsal (§3). Still open: the poster (§5) and the
rehearsal on the demo WiFi (§6).

Idea (Karla, 04.12.): after the presentation, people can stop by, join our WiFi and watch their data traffic come in
live on a screen. Decided so far: **the HP and the U7 Lite go to the venue** (option A; a travel router with a VPN back
to the HP at home was the alternative), and the screen shows **the traffic as it happens**, not a per-minute summary.

## Contents

1. [While the HP is away](#1-while-the-hp-is-away)
2. [What visitors see](#2-what-visitors-see)
3. [Network at the venue](#3-network-at-the-venue-karla-in-unifi-about-1-h-firewall-built)
4. [The live data path](#4-the-live-data-path-built)
   - [4.1 How it works](#41-how-it-works)
   - [4.2 Running it on the HP](#42-running-it-on-the-hp)
   - [4.3 Live test over the VPN (04.12.)](#43-live-test-over-the-vpn-0412)
5. [Consent, privacy, deletion](#5-consent-privacy-deletion-about-day)
6. [Rehearsal](#6-rehearsal-about-day-at-home-before-the-event)
7. [Effort](#7-effort)
8. [Open questions](#8-open-questions)

---

## 1. While the HP is away

Home capture pauses during the event:

- Karla's and Thierry's home study WiFi is gone, so their study data has a gap for that evening.
- The hourly notifications find nothing new.
- The WireGuard VPN for Karla's and Thierry's phones has no endpoint.

For one evening that is fine; the thesis notes it as a gap in the data.

## 2. What visitors see

The portal cannot show visitors anything useful: it needs weeks of data for a usual range and updates hourly. So the
demo gets a **live view of its own**.

### On the big screen (presenter laptop)

1. **A live stream of connections:** each new lookup or connection appears as a line within about a second, newest on
   top, e.g.
   ```
   14:32:05 | Device 3 | DNS → www.instagram.com | social
   14:32:06 | Device 3 | TLS → scontent-zrh1-1.cdninstagram.com | social
   14:32:07 | Device 1 | DNS → star-mini.c10r.facebook.com | social
   ```
   Each line shows the **full name as the phone asked for it** (decided 04.12.), and whether it came from a DNS
   look-up or from the start of an encrypted connection (TLS/QUIC). The shortened site name is only used to find the
   kind.
   Each device has its own colour, so you can watch a phone "wake up" when someone opens an app. Apps also talk in the
   background (push, sync), so lines appear even when nobody touches the phone: the network sees activity, not intent.
2. **Live data volume per device:** bytes per second down and up, updated every second, over the last 60 seconds.
   Start a video and the line jumps; put the phone away and it drops to background chatter.
3. **Optional: flying dots** from each device to "Internet", one per connection, sized by data volume.
4. **Next to it:** Maria's (scripted) portal, to show what the full analysis does over weeks.

### On the visitor's own phone (`http://10.42.0.1`, on the demo WiFi)

- The same live stream and volume, **only for their own device, with the full names** (DNS or TLS).
- **"Show my sites on the big screen"**, **on by default** (decided 04.12., so the screen shows the real names). A
  visitor who switches it off is shown with site kinds only ("Device 3 | DNS → name hidden | social").
- **"What we don't see":** no pages, messages or search terms (the same lines as "About the data").
- **"Delete my data":** removes their device's data right away.

The page recognises the phone by its address on the demo network, so no login is needed. That is why it is served by
the HP directly on the WiFi side, not through Tailscale (through Tailscale every request has the same address).

## 3. Network at the venue (Karla in UniFi, about 1 h; firewall built)

- **Hardware:** the HP, the U7 Lite with its PoE injector, an Ethernet cable between them, and two power outlets.
- **Internet for the HP:** a phone hotspot (already stored in netplan). The HP's only Ethernet port goes to the access
  point, so its internet has to come over WiFi. Eduroam would need an enterprise login on the HP.
- **A second WiFi on the U7 Lite: "Meanwhile Demo"** (set up in UniFi on 04.12.):
  - a simple password for the poster (Karla has it; not in this repository);
  - on the **Native Network**, the same network as the study WiFi, so the HP's DHCP, DNS and capture need no
    changes; 2.4 and 5 GHz, all APs, WPA2/WPA3 (PMF optional, for older phones);
  - **WiFi speed limit** "Meanwhile Demo": **3 Mbit/s down, 1 Mbit/s up per device**, so videos don't use up the
    hotspot (one device streaming for an hour at 3 Mbit/s is about 1.3 GB);
  - **client device isolation** on, so visitors cannot reach each other's devices (review of PR 70);
  - **paused until the rehearsal:** UniFi has no on/off switch per WiFi, so a **WiFi Blackout Schedule** blocks
    every day all day ("Paused until rehearsal"). Checked on 04.12.: the AP no longer broadcasts it, the study WiFi
    runs as before. **To switch it on** (rehearsal, venue): Settings → WiFi → "Meanwhile Demo" → WiFi Blackout
    Schedule → **Off** → Apply Changes; to pause it again, **On** (the schedule is kept).
  - **Reaching the controller from anywhere:** `ssh -L 11443:127.0.0.1:11443 hp`, then `https://localhost:11443`
    (UniFi OS Server on the HP; accept its own certificate once).
- **Firewall: `demo-firewall`** (`frontend/deploy/demo-firewall`, built). The HP drops every incoming connection that
  its input chain (table `inet filter`) does not allow; today every device on `eno1` may reach DNS, DHCP, SSH (22, key
  login only) and the UniFi controller ports. `cmn-demo-live.service` runs `demo-firewall on` before the demo starts
  and `demo-firewall off` after it stops, so the rules exist exactly while the demo runs. Nothing is saved to the
  configuration, so a reboot removes them too. `on`:
  - **opens port 80 for the pages** on `DEMO_PAGE_IFACES` (`eno1`; `eno1 wg0` for a VPN test), as a rule with the
    comment `demo-live` in `inet filter`;
  - adds the table **`inet cmn_demo`**: a **demo client** is every device on `eno1` that is not a study device in
    `devices.real.csv` (by MAC or address) and not in `DEMO_EXCLUDE_MACS`. On the HP it reaches **only DHCP, DNS and
    port 80**; SSH, the portal and the controller ports are closed to it. Through the HP it reaches **only the
    internet**, no private network (e.g. the home router behind the uplink), over IPv4 and IPv6 (unique local and
    link-local addresses). Its chains run before `inet filter` and
    only drop, because in nftables an accept in one table does not end a packet's way through the others;
  - **the U7 Lite is exempt** (review of PR 70): it gets its address by DHCP and would otherwise lose its
    controller on the HP (8080, 10001), so the demo SSID, isolation and bandwidth limit could not be changed at the
    venue. It is known by its MAC (`8c:30:66:4c:df:d1`, Deployment.md §3) through `DEMO_EXCLUDE_MACS`, the same MAC
    that tapingest and `demo-live` leave out;
  - notes the start in `/var/lib/cmn-demo-live/sessions.log`, which `demo-wipe` uses for its time window.

  `sudo demo-firewall status` shows the counters of dropped packets and whether port 80 is open. While the demo runs
  at home, a household device that is not in `devices.real.csv` is a demo client too (no SSH to the HP).
  - **Cleaner alternative:** a separate VLAN and subnet for the demo SSID (e.g. `10.42.5.0/24` on `eno1.50`, its own
    DHCP range and firewall rules, capture and feed also on that interface). About 1–2 h more on the HP and in
    UniFi; worth it if the study phones should not share a network with visitors at all.

## 4. The live data path (built)

### 4.1 How it works

- **Sites:** the gateway's **tapfeed** (`/var/lib/tapcap/meta/feed.ndjson`, HardwareSetup.md §9) writes every DNS
  lookup and every name from the start of an encrypted connection (TLS and QUIC SNI), per device, within seconds.
  `tapfeed@eno1` has the DNS lookups of all clients (from dnsmasq, VPN phones included) and the TLS names on the WiFi.
  The TLS names of phones on the VPN need `tapfeed@wg0`, which runs only for a VPN test (with `TAPFEED_DNS=0`, like
  `tapfeed@br-sim`).
- **Volume:** a raw packet socket on `eno1` and `wg0` (`CAP_NET_RAW`) that reads only the Ethernet and IP headers of
  each packet and adds its length to the device's second, down and up. The 60-second capture files are too slow for
  this, and no firewall counters are needed.
- **The service `demo-live`** (`frontend/backend/cmn_frontend/demo_live.py`, PR 72):
  - follows the feed as it grows and counts bytes per device and second;
  - keeps the last 60 minutes per device **in memory only**; stopping or restarting it deletes everything;
  - shows each **full name as the phone asked for it**, with DNS or TLS; the shortened name (`sites.clean_host`)
    only finds the kind and drops local names, reverse lookups and the project's own names (Tailscale, DuckDNS);
  - shows the same name of the same device at most once per 15 seconds;
  - knows a phone by its address and its MAC: when DHCP gives an address to another phone, that phone gets a new
    number and starts empty, so it never sees the earlier visitor's sites (review of PR 72);
  - redraws the big screen when a visitor switches names off, so names already shown go too, and both pages load
    again after a reconnect (e.g. a restart of the service, which numbers the phones anew) (review of PR 72);
  - sorts names into kinds with the portal's lists and stored answers, with **no paid model calls**;
  - leaves out the study devices in `devices.real.csv` (by address and by MAC), the access point by its MAC
    (`DEMO_EXCLUDE_MACS`), the HP's own addresses and the network and broadcast addresses; `DEMO_INCLUDE` shows a
    study device anyway (the phones in the VPN test);
  - pushes each line and each second's volume to the pages as it happens (Server-Sent Events).
- **Two pages:**
  - **the big screen** (`/screen`): every demo device as "Device n" with its live volume, and the live stream with
    the full names (`DEMO_NAMES_DEFAULT="on"`, decided 04.12.), or only the kind for a phone whose owner switched
    names off. It answers only the HP itself and the tailnet, so the presenter laptop opens it through an SSH tunnel;
  - **the visitor page** (`/`): the phone's own lines, volume, the switch and "Delete my data". It finds the phone by
    the address it connects from.
- **Nothing goes into the portal:** `demo-live` is its own container (`cmn-demo-live`), reads only the feed and
  writes nothing. The normal capture keeps running underneath, so visitors' traffic does land in the capture files;
  that is what the wipe script (§5) removes.

### 4.2 Running it on the HP

Installed on 04.12., **stopped and never started at boot**:

| On the HP | From the repository | What |
|---|---|---|
| `/usr/local/bin/demo-live` | `frontend/deploy/demo-live` | Runs the portal image with `python -m cmn_frontend.demo_live` |
| `/usr/local/bin/demo-firewall` | `frontend/deploy/demo-firewall` | Port 80 and the demo clients' limits (§3), on and off with the service |
| `/usr/local/bin/demo-wipe` | `frontend/deploy/demo-wipe` | Deletes the visitors' data after the event (§5) |
| `/etc/systemd/system/cmn-demo-live.service` | `frontend/deploy/cmn-demo-live.service` | Started and stopped by hand |
| `/etc/default/cmn-demo-live` | `frontend/deploy/demo-live.env.example` | Settings; venue values since 04.12. (`DEMO_INCLUDE=""`, `DEMO_PAGE_IFACES="eno1"`); the VPN test's values are kept in `cmn-demo-live.bak-vpn-test` |
| `/opt/cmn-demo-live/demo_live.py` | `frontend/backend/cmn_frontend/demo_live.py` | Mounted through `DEMO_MODULE` until PR 72 is merged and the portal is deployed (the image has no `demo_live.py` before that); then set `DEMO_MODULE=""` |
| `/etc/systemd/system/tapfeed@wg0.service.d/override.conf` | copy of `tapfeed@br-sim`'s | Only for a VPN test |

**Start** (sudo; turns the demo firewall on first):
```
sudo systemctl start cmn-demo-live
sudo demo-firewall status
```
For a VPN test: `DEMO_PAGE_IFACES="eno1 wg0"` and the phones in `DEMO_INCLUDE`, and also
`sudo systemctl start tapfeed@wg0`.
`journalctl -u cmn-demo-live` then names the interfaces, how many study addresses and MACs are left out, the
addresses shown anyway, and whether names are on by default. It stops right away if an interface is missing.

**Open the pages:**
- big screen on the presenter laptop: `ssh -L 8641:127.0.0.1:80 hp`, then `http://localhost:8641/screen`;
- visitors: `http://10.42.0.1` on the demo WiFi, `http://10.42.2.1` over the VPN.

**Stop** (sudo; takes about 2 seconds, deletes everything shown and turns the demo firewall off):
```
sudo systemctl stop cmn-demo-live tapfeed@wg0
```

**After the event** (sudo): unplug the access point, wait two minutes, then
```
sudo demo-wipe          # shows what it would delete
sudo demo-wipe --yes    # deletes it and writes a log
```

### 4.3 Live test over the VPN (04.12.)

- **Setup:** Karla's (`10.42.2.21`) and Thierry's (`10.42.2.22`) phones over WireGuard, both in `DEMO_INCLUDE`,
  `tapfeed@wg0` started, port 80 opened on `wg0` only by hand (before `demo-firewall` existed).
- **Result:**
  - both phones appeared as Device 1 and Device 2 with their live volume;
  - new lines arrived within seconds, with the full names (e.g. `star-mini.c10r.facebook.com`, `i.instagram.com`),
    DNS or TLS and the kind;
  - the visitor page on Karla's phone showed only her phone's lines;
  - the access point did not show up as a device.
- **Changed because of the test:**
  - names on the big screen are now on by default (they were hidden until a phone switched them on);
  - full names instead of the shortened site names;
  - stopping took 10 seconds and was reported as "failed"; now about 2 seconds.
- **Afterwards:** `demo-live` and `tapfeed@wg0` stopped, the port-80 rule removed.

## 5. Consent, privacy, deletion (about ½ day)

- **Poster with a QR code:**
  - what is recorded (site names, timing, amount; no content);
  - that **the names of the sites your phone contacts appear on the big screen**, under "Device n", not your name;
    you can switch that off at `http://10.42.0.1`, and "Delete my data" removes them;
  - that joining the demo WiFi means agreeing to this;
  - that nothing is kept after the event and it is not used for the research, **except** the names the phone looks
    up (DNS): they also stay in the HP's system log, which cannot delete single entries, until the log overwrites
    them, after about six weeks; nobody reads them and they are not used. Proposed wording: "The names your phone
    looks up also stay in our router's system log until it overwrites them (about six weeks). We don't read them and
    don't use them.";
  - who to ask.
- **Ask the supervisor** whether the university wants a consent page before the internet works (a small captive
  portal, about 1 day more).
- **The wipe script `demo-wipe`** (`frontend/deploy/demo-wipe`, built), run after the event with the access point
  unplugged (§4.2):
  - the **time window**: from 30 minutes before the first demo start of the last 24 hours (`sessions.log`) until now,
    or `--from`/`--to`;
  - **demo devices**: every device on the WiFi side that is not a study device and not the access point, as for the
    firewall;
  - **capture files** of the WiFi side in the window: rewritten with tshark so that only the study devices' packets
    stay (e.g. the presenter laptop's); a file with nothing left is deleted;
  - the **`gw_unassigned` Parquet partitions** in the window (tapingest puts every unknown device there);
  - the demo devices' **feed lines** in the window, found by address or by MAC (DHCP's device-name lines come from
    `0.0.0.0`), and the **DHCP leases** of all non-study devices (their device names, e.g. "Anna's iPhone");
    lines tapfeed appends while the feed is rewritten are kept and filtered the same way;
  - the demo devices' own addresses in tapingest's address catalog (`processed_parquet/known_ips.txt`); the internet
    addresses they contacted stay in it, without a device or a time;
  - it stops tapingest and dnsmasq while it works and starts them again; a step that fails is counted in the log and
    the others still run (if tapingest does not stop, nothing is deleted);
  - without `--yes` it only shows what it would delete; with `--yes` it writes a log with counts only (no names or
    addresses) to `/var/lib/cmn-demo-live/wipe-<time>.log`.
- **Not reachable by the wipe:** dnsmasq logs every DNS query to the system journal (`log-queries`, read by
  tapfeed), and the journal cannot delete single entries. **Decided 04.12. (Karla): leave the journal as it is and
  say so on the poster** (above), rather than a time limit for the whole journal. The journal has no limit of its
  own, so journald's default applies (at most 4 GB on the HP's disk). It grows by about 100 MB a day (743 MB from
  27.11. to 04.12.), so entries are overwritten after about six weeks; more traffic shortens that.
- **Sensitive sites** (e.g. crisis lines) are treated like every other site (review of PR 70): by name on the big
  screen unless the visitor switched names off, then by kind.

## 6. Rehearsal (about ½ day, at home, before the event)

Already checked over the VPN (§4.3): lines appear within seconds, the volume follows, full names on the big screen,
the visitor page shows only the own phone, the access point is no device.

### Rehearsal on 04.12., 21:30–21:52 (Karla at home)

Setup: the demo WiFi switched on, `demo-live` started with the venue settings (so `demo-firewall` on), the big screen
through the SSH tunnel, an iPhone and an Android phone on "Meanwhile Demo" (study VPN off).

| Check | Result |
|---|---|
| New lines on the big screen | ✅ within seconds, full names with DNS or TLS and the kind |
| Names switch and "Delete my data" | ✅ "name hidden" once switched off; the phone's lines gone after deleting |
| Isolation between the two WiFis | ✅ a page on the laptop (study WiFi, `10.42.0.22:8000`) did **not** load on a demo phone; from the HP it did (control) |
| Demo phone to UniFi on the HP (`10.42.0.1:11443`) | ✅ did not load (`demo-firewall` counted the drops) |
| Access point | ✅ online in UniFi, not on the big screen |
| Study WiFi and services | ✅ ran throughout; `demo-firewall` on and off left the ruleset as before |
| Volume and speed limit with a video | ⏭ skipped (the limit is set in UniFi; volume was seen up to 428 kB/s at the start) |
| A phone with Private Relay or Private DNS | ⏭ not tried |
| `demo-wipe` | dry run only; the rehearsal's data is **kept for now** (51 capture files, 5 partitions, 1300 feed lines). To remove it later: `sudo demo-wipe --from 2026-12-04T21:00 --to 2026-12-04T21:52 --yes` (the automatic window only covers demo starts of the last 24 hours) |

**Hotspot.** The HP was switched to Karla's hotspot ("Karla", 2.4 GHz, -64 dBm) over SSH: the netplan file with only
the hotspot, an automatic undo after 5 minutes (`systemd-run --on-active=300`), `netplan apply` started on its own
(`systemd-run`) so a dropped SSH session cannot stop it. The HP got `172.20.10.2`, internet in 0.4 s, Tailscale came
back on its own; afterwards the backed-up file was put back and the HP was on the home WiFi again. **At the venue
nothing needs switching:** both networks are saved, and without the home WiFi the HP joins the hotspot by itself.

**Data use.** In the first one to two minutes on the hotspot about **190 MB** came in, afterwards only about
0.3 MB per 30 seconds (about 35 MB an hour without visitors). The burst came from the WiFi side, not from the
simulations (idle at the time); most likely a device on the **study WiFi**, which has **no speed limit** (e.g. the
laptop syncing). At the venue: turn off syncing (iCloud, Dropbox, updates) on the presenter laptop and watch the
hotspot's data counter on the phone.

**Learned:**
- Phones that have the study VPN must turn it off (or add "Meanwhile Demo" to its exceptions), otherwise they go
  through the VPN and are left out as study devices.
- In UniFi, switching the **WiFi Blackout Schedule** off **deletes its entries**; pausing again means entering the
  seven all-day blocks again (done on 04.12. through UniFi's own settings interface).
- The direct SSH path over the study WiFi (`kathy@10.42.0.1`) works with the HP's key; the laptop's
  `known_hosts` still has the old gateway's key for that address, so it needs its own known-hosts entry.

Still to check on the demo WiFi (if there is time before the event):

- Hotspot as internet, 2–3 phones on the demo WiFi.
- Check:
  - a new site appears on screen in **under 2 seconds**;
  - the volume graph follows a video;
  - the big screen shows names by default, and only kinds once a phone switches them off;
  - "Delete my data";
  - from a demo phone (review of PR 70):
    - SSH and the portal port on the HP are closed;
    - a study phone on the study WiFi cannot be reached (traffic between two phones on the same AP never passes the
      HP's firewall, so only UniFi's client isolation stops it; check that it also separates the two SSIDs);
    - the U7 Lite still shows as online in the controller, and not as a device on the big screen;
  - `demo-firewall` (from a demo phone, as above) and `demo-wipe` (dry run, then `--yes`, then check the log);
  - bandwidth and hotspot data use;
  - the study services pick up again at home afterwards.

## 7. Effort

| Part | Who | Time |
|---|---|---|
| Demo WiFi, bandwidth limit, client isolation | Karla (UniFi) | done (paused) |
| Hotspot as the HP's internet | Karla | in the rehearsal |
| Firewall rules (`demo-firewall`) | built (code) | done |
| `demo-live`: feed, byte counts, live push, two pages | built (code) | done |
| Flying dots (optional) | built (code) | ½ day |
| Wipe script (`demo-wipe`) | built (code) | done |
| Poster, consent text | Karla | ½ day |
| Rehearsal at home | Karla + Thierry | ½ day |
| **Left** | | **about 1 day (poster ½, rehearsal ½), 1½ with the dots** |

## 8. Open questions

1. **Internet at the venue:** whose hotspot, and how much data? Or is there a wired port or another WiFi?
2. **Visitors:** roughly how many devices at once? The hotspot is the bottleneck, not the U7 Lite.
3. **Consent:** is the poster with joining-means-consent enough, or is a consent page needed?
4. **Flying dots:** yes or no?
5. ~~**Date of the presentation:** so the rehearsal lands before it.~~ Tuesday 08.12.2026, 15:00; rehearsal by
   Monday 07.12.
6. ~~**DNS queries in the system journal:** a retention limit for the whole journal, or a line on the poster?~~
   Decided 04.12.: a line on the poster (§5).
