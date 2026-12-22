# Setting up a gateway from scratch

This guide turns an empty mini PC into the gateway of the project. The gateway gives the devices at home their internet access, records their traffic and turns it into the data for the portal. Follow the steps in order. Each one ends with a check.

| You want to | Steps |
| --- | --- |
| record phones and laptops at home | 1 to 9 |
| see the results in the portal | 1 to 12 |
| repeat the four-week run with the personas | 1 to 7, 10 and 13 (also 11 and 12 to see the personas in the portal) |
| record phones away from home | 1 to 9 and 14 |
| only check the numbers of the report | none, see [the last section](#checking-the-numbers-of-the-report) |

The files in this folder are the base of the gateway:

| File | Goes to |
| --- | --- |
| `tapcap/` | source of the capture program, installed as `/usr/local/bin/tapcap` |
| `tapcap@.service`, `tapfeed@.service` | `/etc/systemd/system/` |
| `tapcap.tmpfiles.conf` | `/etc/tmpfiles.d/tapcap.conf` |
| `60-tapgw.yaml` | `/etc/netplan/` |
| `99-tapgw.conf` | `/etc/sysctl.d/` |
| `dnsmasq-tapgw.conf`, `dnsmasq-querylog.conf` | `/etc/dnsmasq.d/tapgw.conf`, `/etc/dnsmasq.d/querylog.conf` |

The firewall is in [`traffic-runner/gateway/nftables.conf`](../traffic-runner/gateway/nftables.conf), since it also covers the simulated devices and the VPN.

## What you need

- **Mini PC** (x86-64) with two network connections: Wi-Fi or a second port for the internet, and an Ethernet port for the access point. Ours is an HP EliteDesk 800 G6 Mini (Intel Core i5-10500T, 32 GB RAM, 512 GB SSD). We started with 8 GB RAM, which was not enough for everything at once.
- **Disk space.** The four-week run with the personas made about 290 GB of recordings. A phone needs far less.
- **Access point** that only passes Wi-Fi on to the cable and does not hand out addresses itself. Ours is a UniFi U7 Lite with a PoE injector.
- **Laptop** (macOS or Linux, on Windows with WSL) with SSH and Git. For the portal also Node.js 20, Python 3.11 (or newer) and `rsync`.
- **Accounts.** A free Tailscale account for the portal (step 11). Only for the personas also your own Slack workspace and Discord server (step 13). A UniFi access point works with a local login, without a Ubiquiti account.
- **Consent** of everyone whose device is recorded.

## 1. Install Ubuntu

1. Install **Ubuntu Server 26.04 LTS** on the whole disk. In the installer, connect it to the internet, name the machine `cmn-gateway` (some files contain this name) and switch on the OpenSSH server. Check the size of the root volume in the storage summary, the installer often gives it only a part of the disk.
2. In the BIOS, set the machine to switch on again after a power cut.
3. Connect with SSH and run:

```bash
sudo timedatectl set-timezone Europe/Zurich
sudo apt-get update && sudo apt-get full-upgrade -y
sudo apt-get install -y git curl jq rsync sqlite3 ethtool tcpdump nftables chrony unattended-upgrades python3-venv python3-yaml
sudo git clone https://github.com/KarlaRuggaber/meanwhile-bachelorproject.git /opt/can-my-network
```

The repository has to be in `/opt/can-my-network`, because the services use this path.

## 2. Network

The **uplink** is the connection to the internet. The port to the access point is called `eno1` in all files.

```bash
ip -br link                    # all interfaces with their hardware addresses
ip route show default          # the name after "dev" is the uplink
```

If the port to the access point has another name, open `60-tapgw.yaml` and follow the comment in it, so that the port gets the name `eno1`. If your uplink itself is called `eno1`, use that port for the access point and the other one for the internet. Then:

```bash
cd /opt/can-my-network/gateway
sudo install -m 600 60-tapgw.yaml /etc/netplan/60-tapgw.yaml
sudo netplan apply
sudo install -m 644 99-tapgw.conf /etc/sysctl.d/99-tapgw.conf
sudo sysctl --system > /dev/null
```

After renaming a port, restart the machine once (`sudo reboot`).

Check (also works without a cable in the port):

```bash
ip -br addr show eno1          # 10.42.0.1/24
sysctl net.ipv4.ip_forward     # 1
```

## 3. Firewall

The firewall lets the devices reach the internet and closes everything else. The first command enters the name of your uplink.

```bash
WAN=$(ip route show default | awk '{print $5; exit}'); echo "uplink: $WAN"
sed "s/^define WAN = .*/define WAN = \"$WAN\"/" /opt/can-my-network/traffic-runner/gateway/nftables.conf | sudo tee /etc/nftables.conf > /dev/null
sudo nft -c -f /etc/nftables.conf && echo "syntax OK"
```

With a wrong name you would lock yourself out. So first set a timer that removes the rules again after two to three minutes, then load them and open a **second** SSH connection:

```bash
sudo systemd-run --unit=firewall-undo --on-active=2min /usr/sbin/nft flush ruleset
sudo systemctl enable nftables
sudo systemctl restart nftables
```

If the second connection works, keep the rules:

```bash
sudo systemctl stop firewall-undo.timer
sudo nft list ruleset | grep -c accept     # not 0
```

The rules allow SSH from the uplink. Once you reach the gateway through Tailscale (step 11), you can remove the line `iifname $WAN tcp dport 22 accept`.

## 4. Addresses and names (DHCP and DNS)

dnsmasq gives the devices their addresses and answers their DNS queries. Ubuntu's own resolver uses the same port, so it has to give it up first.

```bash
sudo mkdir -p /etc/systemd/resolved.conf.d
printf '[Resolve]\nDNSStubListener=no\n' | sudo tee /etc/systemd/resolved.conf.d/tapgw.conf
sudo ln -sf /run/systemd/resolve/resolv.conf /etc/resolv.conf
sudo systemctl restart systemd-resolved
sudo apt-get install -y dnsmasq
cd /opt/can-my-network/gateway
sudo install -m 644 dnsmasq-tapgw.conf /etc/dnsmasq.d/tapgw.conf
sudo install -m 644 dnsmasq-querylog.conf /etc/dnsmasq.d/querylog.conf
echo "# fixed addresses of registered real devices: dhcp-host=<mac>,<ip>,<device>" | sudo tee /etc/dnsmasq.d/tapgw-hosts.conf
sudo /usr/share/dnsmasq/systemd-helper checkconfig && sudo systemctl restart dnsmasq
```

Check:

```bash
systemctl is-active dnsmasq
sudo ss -lnup 'sport = :53'                                     # 10.42.0.1:53
sudo journalctl -u dnsmasq --no-pager | grep "DHCP, IP range"   # 10.42.0.100 -- 10.42.0.200
```

Always run `checkconfig` before you restart dnsmasq later. With a mistake in one of the files, no device has internet.

## 5. Access point

Connect the access point to `eno1`. It gets an address from the gateway like any other device:

```bash
cat /var/lib/misc/dnsmasq.leases
```

With a PoE injector, the cable from `eno1` goes into its LAN port and the access point into its PoE port. The access point has to appear in the list before you go on.

**With its own web page.** Open a tunnel from the laptop with `ssh -L 8081:<address of the access point>:80 <user>@<gateway>` and go to `http://localhost:8081`. Create the Wi-Fi network, and leave DHCP and routing switched off.

**UniFi.** These access points have no web page of their own. They need a controller, which can run on the gateway. Download **UniFi OS Server** for Linux x64 from [ui.com/download](https://ui.com/download/software/unifi-os-server), copy it to the gateway as `unifi-os-server.bin` and install it with `sudo`. Installed as a normal user, the access point could not be added.

```bash
sudo apt-get install -y podman uidmap slirp4netns
chmod +x unifi-os-server.bin && sudo ./unifi-os-server.bin
sudo ss -tlnp | grep -E ':(8080|11443)'     # both have to be there
```

1. Open a tunnel from the laptop with `ssh -L 11443:localhost:11443 <user>@<gateway>`, then go to `https://localhost:11443`. The browser warns about the certificate, because the controller made it itself.
2. Follow the setup. **Proceed Without a UI Account** creates a local login.
3. In the Network application under UniFi Devices, open **Device Updates & Settings**, switch on **Inform Host Override** and enter `10.42.0.1`. Without it, the controller gives the access point the gateway's address on the internet side, which can change.
4. The access point appears under UniFi Devices. Click **Adopt** and wait until it is online.
5. Create the Wi-Fi network in the settings under WiFi.

If the access point does not appear, it may still belong to another controller. Reset it with the button on the device and wait a few minutes. If that does not help, log in to it from the gateway with SSH and send it to the controller by hand. After a reset, name and password are both `ubnt` (some models: `ui`):

```bash
ssh ubnt@<address of the access point>
# from here on the access point:
curl -k http://10.42.0.1:8080/inform        # an answer, even an error, means the controller can be reached
set-inform http://10.42.0.1:8080/inform
```

Then click **Adopt** in the controller. If it does not get past this point, check that the controller was installed with `sudo`.

The firewall from step 3 already allows the ports the access point needs (TCP 8080, UDP 3478 and 10001). Once it is set up, it also works while the controller is off.

Check: a phone in this Wi-Fi gets an address `10.42.0.x` and has internet.

## 6. Recording

`tapcap` writes every packet on an interface to files of 60 seconds. Build and install it:

```bash
sudo apt-get install -y build-essential pkg-config libpcap-dev cargo
cp -r /opt/can-my-network/gateway/tapcap ~/tapcap
cd ~/tapcap && cargo build --release --locked
sudo install -m 755 target/release/tapcap /usr/local/bin/tapcap
sudo useradd --system --no-create-home --shell /usr/sbin/nologin tapcap
cd /opt/can-my-network/gateway
sudo install -m 644 tapcap.tmpfiles.conf /etc/tmpfiles.d/tapcap.conf
sudo systemd-tmpfiles --create /etc/tmpfiles.d/tapcap.conf
sudo install -m 644 tapcap@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tapcap@eno1
```

Check after about a minute, with a device in the Wi-Fi:

```bash
sudo ls -lh /var/lib/tapcap/ready
sudo journalctl -u tapcap@eno1 -n 3 --no-pager     # kernel_drop=0 and queue_drop=0
```

Recordings are never deleted automatically. To change that, enter an age in `/etc/tmpfiles.d/tapcap.conf`, for example `14d` in the lines with `ready`.

<details>
<summary>Optional: tapfeed, a readable list of the names each device asks for</summary>

`tapfeed` writes one line per DNS query and per name in a TLS connection to `/var/lib/tapcap/meta/feed.ndjson`. It is useful to look at what a device does right now. The ingest does not need it.

```bash
echo "wireshark-common wireshark-common/install-setuid boolean true" | sudo debconf-set-selections
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y tshark
sudo useradd --system --no-create-home --shell /usr/sbin/nologin tapmeta
sudo usermod -aG wireshark,systemd-journal,tapcap tapmeta
sudo install -d -o tapmeta -g tapmeta -m 750 /var/lib/tapcap/meta
cd /opt/can-my-network
sudo install -m 755 traffic-runner/gateway/tapfeed /usr/local/bin/tapfeed
sudo install -m 644 gateway/tapfeed@.service /etc/systemd/system/
sudo install -D -m 644 traffic-runner/gateway/tapfeed@.tmp-on-disk.conf /etc/systemd/system/tapfeed@.service.d/tmp-on-disk.conf
sudo systemctl daemon-reload
sudo systemctl enable --now tapfeed@eno1
```

Check, while a device is online:

```bash
sudo tail -n 3 /var/lib/tapcap/meta/feed.ndjson
```

</details>

## 7. Ingest

`tapingest` reads the finished files and writes them to one table per person, in steps of five minutes.

```bash
cd /opt/can-my-network/app_pcap_to_dsm5
sudo python3 -m venv .venv
sudo .venv/bin/pip install -r ingest/requirements.txt
sudo useradd --system --no-create-home --shell /usr/sbin/nologin tapingest
sudo usermod -aG tapcap tapingest
sudo install -d -o tapingest -g tapingest -m 755 app/processed_parquet
sudo install -d -m 755 /etc/tapingest
echo "device,role,mac,ip,dataset" | sudo tee /etc/tapingest/devices.real.csv
sudo chown root:tapingest /etc/tapingest/devices.real.csv && sudo chmod 640 /etc/tapingest/devices.real.csv
sudo install -m 644 ingest/tapingest.service /etc/systemd/system/
```

Enter the hardware address of your access point (from `/var/lib/misc/dnsmasq.leases`) instead of the placeholder, so that its own traffic is left out, and start the service:

```bash
AP_MAC=aa:bb:cc:dd:ee:ff
sudo sed -i -E "s/--exclude-mac [0-9a-f:]{17}/--exclude-mac $AP_MAC/" /etc/systemd/system/tapingest.service
sudo systemctl daemon-reload
sudo systemctl enable --now tapingest
```

Check after a few minutes:

```bash
sudo journalctl -u tapingest -n 5 --no-pager
ls /opt/can-my-network/app_pcap_to_dsm5/app/processed_parquet     # gw_unassigned: devices that are not registered yet
```

How it works and what it leaves out: [ingest/README.md](../app_pcap_to_dsm5/ingest/README.md).

## 8. Register a device

Each device gets a fixed address and belongs to one person. First set the phone or laptop to a fixed private address for this Wi-Fi, as described in [ingest/README.md, "Per user and device"](../app_pcap_to_dsm5/ingest/README.md#per-user-and-device). Then enter its hardware address, a free IP between `10.42.0.10` and `10.42.0.99`, and the person:

```bash
MAC=a2:4f:12:34:56:78; IP=10.42.0.21; DEVICE=anna_a_phone; PERSON=gw_anna_a
echo "$DEVICE,phone,$MAC,$IP,$PERSON" | sudo tee -a /etc/tapingest/devices.real.csv
echo "dhcp-host=$MAC,$IP,$DEVICE" | sudo tee -a /etc/dnsmasq.d/tapgw-hosts.conf
sudo /usr/share/dnsmasq/systemd-helper checkconfig && sudo systemctl restart dnsmasq
```

Check: switch Wi-Fi off and on again on the device. After a few minutes there is a folder `gw_anna_a` in `processed_parquet`.

## 9. Restart test

```bash
sudo reboot
```

Everything has to come back without help:

```bash
systemctl is-active nftables dnsmasq tapcap@eno1 tapingest
```

## 10. Docker

The portal and the simulated devices run in Docker. Its settings have to be there **before** it is installed. Otherwise Docker changes the firewall and the devices at home lose their internet.

```bash
sudo install -D -m 644 /opt/can-my-network/traffic-runner/gateway/daemon.json /etc/docker/daemon.json
sudo apt-get install -y docker.io docker-compose-v2 docker-buildx
sudo sed -i 's/^bind-interfaces$/bind-dynamic/' /etc/dnsmasq.d/*
sudo /usr/share/dnsmasq/systemd-helper checkconfig && sudo systemctl restart dnsmasq
```

Check:

```bash
sudo docker info --format '{{.ServerVersion}}'
sudo nft list tables           # only "inet filter" and "inet nat", nothing from Docker
```

## 11. Access from outside (Tailscale)

The portal is only reachable in a private [Tailscale](https://tailscale.com) network. Create an account, switch on **HTTPS Certificates** in its admin console (DNS), and install Tailscale on the laptop as well. On the gateway:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --netfilter-mode=off --accept-dns=false --hostname cmn-gateway
tailscale status               # shows the gateway's address 100.x.y.z
tailscale status --json | jq -r .Self.DNSName     # its full name, cmn-gateway.<your tailnet>.ts.net
```

`--netfilter-mode=off` leaves the firewall as it is. It already allows SSH and HTTPS from the Tailscale network.

## 12. Portal

**On the gateway**, build the base image of the portal and the image for dictation, and start dictation:

```bash
cd /opt/can-my-network/app_pcap_to_dsm5/app
sudo docker compose -p app -f docker-compose.yml -f docker-compose.gateway.yml build
cd /opt/can-my-network
sudo docker build --network host -f frontend/whisper/Dockerfile -t cmn-whisper .
sudo docker run -d --name cmn-whisper --network host --restart unless-stopped --memory 1500m --cpus 2 -v /var/lib/cmn-whisper/models:/models cmn-whisper
```

The next part is run from the laptop and needs SSH with a key and `sudo` without a password for your user:

```bash
echo "$USER ALL=(ALL) NOPASSWD:ALL" | sudo tee /etc/sudoers.d/90-portal-deploy
```

You can delete this file again after deploying.

**On the laptop**, clone the repository and enter your own values:

- `frontend/deploy/gateway.env` (copy of `gateway.env.example`): address, user and SSH key of the gateway
- `CMN_PORTAL_URL` in `frontend/deploy/docker-compose.yml`: the address of your portal, `https://cmn-gateway.<your tailnet>.ts.net/`
- The people responsible and their contact address, which participants read in the portal: `frontend/web/src/components/StudyInfo.tsx` and `docs/privacy.html`

Make an SSH key (without a passphrase, because the scripts cannot ask for it) and connect once by hand, so that your laptop knows the gateway, then deploy:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/minipc_deploy
ssh-copy-id -i ~/.ssh/minipc_deploy.pub <user>@100.x.y.z
ssh -i ~/.ssh/minipc_deploy -o HostKeyAlias=cmn-gateway <user>@100.x.y.z true
(cd frontend/web && npm ci)
frontend/deploy/deploy-gateway.sh
frontend/deploy/switch-gateway.sh v3
```

If the deploy script stops at its last check, the portal was still starting. Run it again.

**On the gateway**, make the first login and switch on the hourly calculation for the real people:

```bash
sudo docker exec cmn-portal-v3 python -m cmn_frontend.users invite --role multi --professional
cd /opt/can-my-network/frontend/deploy
sudo install -m 755 portal-export-real /usr/local/bin/
sudo install -m 644 cmn-portal-export.service cmn-portal-export.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cmn-portal-export.timer
```

Open the invite link in the Tailscale network and choose a login. Under Settings, People and devices, add the person, then click **Edit** and choose `gw_anna_a` as the traffic source. The first values appear after the next hourly calculation. A criterion needs at least 6 days before it can be marked as present.

The rest of this step is optional.

**Assistant.** It is set up in the portal under Settings with your own API key, or runs with a local model ([local-llm.md](../frontend/deploy/local-llm.md)).

**Emails.** You need an SMTP account. The example file explains each value:

```bash
cd /opt/can-my-network/frontend/deploy
sudo install -m 600 notify.env.example /etc/default/cmn-notify
sudo nano /etc/default/cmn-notify
sudo install -m 755 portal-notify /usr/local/bin/
sudo install -m 644 cmn-notify.service cmn-notify.timer /etc/systemd/system/
sudo docker compose -f /opt/cmn-portal-v3/frontend/deploy/docker-compose.yml up -d
sudo systemctl daemon-reload
sudo systemctl enable --now cmn-notify.timer
```

**Website lists.** The portal sorts websites into kinds such as news, shopping or health. Without these lists it only knows the few sites that are fixed in the code. In our test with one person it recognized 1% of the websites without them and 35% with them. The lists are downloaded once and the lookup stays on the gateway:

```bash
mkdir -p ~/site-lists && cd ~/site-lists
# Curlie, a web directory (39 MB, DOI 10.6084/m9.figshare.19406693)
curl -L --fail -o curlie.csv.gz https://ndownloader.figshare.com/files/38937971
# Disconnect, a list of trackers
curl -L --fail -o services.json https://raw.githubusercontent.com/disconnectme/disconnect-tracking-protection/master/services.json
# OpenStreetMap, places in Switzerland with a website. The query is OSM_QUERY in site_testset.py
sudo docker run --rm --network none cmn-portal-v3:latest python -c "from cmn_frontend.site_testset import OSM_QUERY; print(OSM_QUERY)" > osm-query.txt
curl --fail -A "website-lists-setup" --data-urlencode data@osm-query.txt -o ch.tsv https://overpass-api.de/api/interpreter
wc -l ch.tsv                  # about 9,000 lines
```

The OpenStreetMap server is often busy. If it answers with an error such as 502 or 504, wait a few minutes and run that line again. For another country, change `"CH"` in `osm-query.txt`. Then build the file. This takes about a minute and has its own container, because it needs more memory than the portal is allowed to use:

```bash
sudo docker run --rm --network none --memory 4g -v ~/site-lists:/lists:ro -v /var/lib/cmn-portal-v3/home:/data/home cmn-portal-v3:latest \
  python -m cmn_frontend.site_lists --curlie /lists/curlie.csv.gz --osm /lists/ch.tsv --disconnect /lists/services.json --out /data/home/site_lists.sqlite
sudo ls -lh /var/lib/cmn-portal-v3/home/site_lists.sqlite     # about 50 MB
```

The portal uses the file without a restart.

**Fitbit.** The portal can show the sleep of a Fitbit next to the network data. It reads it through the Google Health API, for which you need your own project in the [Google Cloud console](https://console.cloud.google.com):

1. Create a project and enable the **Google Health API** in it.
2. Set up the consent screen (Google Auth Platform, Branding). It needs a homepage, a privacy policy and terms of use on a public domain of your own, which you also enter under the authorized domains. The address of the portal does not work, because Google cannot reach it. We use GitHub Pages, and you can adapt our pages `index.html`, `privacy.html` and `terms.html` in [`docs/`](../docs).
3. Under Data Access, add only the scope `https://www.googleapis.com/auth/googlehealth.sleep.readonly`.
4. Under Audience, publish the app, so that its status is "In production". In "Testing", every login expires after 7 days. The app stays unverified. Google therefore shows a warning at login and allows at most 100 users, which is enough here.
5. Under Clients, create an OAuth client of the type **Web application**. As the authorized redirect URI, enter `https://cmn-gateway.<your tailnet>.ts.net/api/wearables/google/callback`.
6. Enter the client ID, the client secret and exactly the same redirect URI on the gateway:

```bash
cd /opt/can-my-network/frontend/deploy
sudo install -m 600 wearables.env.example /etc/default/cmn-wearables
sudo nano /etc/default/cmn-wearables
sudo install -m 755 portal-wearables /usr/local/bin/
sudo install -m 644 cmn-wearables.service cmn-wearables.timer /etc/systemd/system/
sudo docker compose -f /opt/cmn-portal-v3/frontend/deploy/docker-compose.yml up -d
sudo systemctl daemon-reload
sudo systemctl enable --now cmn-wearables.timer
```

Each person first links the Fitbit to their Google account in the Google Health app on the phone. Then they connect it themselves in the portal, with their own login under My week, and choose who may see their sleep. Check:

```bash
sudo docker exec cmn-portal-v3 python -m cmn_frontend.wearables status
```

## 13. Repeating the run with the personas

The simulated devices are containers in their own network `br-sim`, recorded like real devices. The other side of their calls and games runs in the network `br-peer`.

```bash
sudo docker network create -o com.docker.network.bridge.name=br-sim --subnet 10.42.1.0/24 --gateway 10.42.1.1 sim
sudo docker network create -o com.docker.network.bridge.name=br-peer --subnet 10.43.0.0/24 --gateway 10.43.0.1 peer
cd /opt/can-my-network
sudo install -m 644 traffic-runner/gateway/dnsmasq-sim.conf /etc/dnsmasq.d/sim.conf
sudo install -m 644 peer-vm/gateway/dnsmasq-peer.conf /etc/dnsmasq.d/peer.conf
sudo /usr/share/dnsmasq/systemd-helper checkconfig && sudo systemctl restart dnsmasq
sudo install -D -m 644 traffic-runner/gateway/tapcap@br-sim.override.conf /etc/systemd/system/tapcap@br-sim.service.d/override.conf
sudo systemctl daemon-reload
sudo systemctl enable --now tapcap@br-sim
```

Start the other side of the calls. `setup.sh` prints three lines, which go into `peer.env`:

```bash
cd /opt/can-my-network/peer-vm
sudo ./setup.sh --gateway
sudo docker compose up -d --build
sudo install -m 600 /dev/null /opt/can-my-network/traffic-runner/peer.env
sudo nano /opt/can-my-network/traffic-runner/peer.env
```

**Accounts.** The personas write messages in Slack and post in Discord. For this you need your own Slack workspace and Discord server, see [traffic-runner/README.md, section 8a](../traffic-runner/README.md#8a-test-accounts-messaging-social_post). Without them these activities are skipped and logged as `not_implemented`. The rest of the run still works, but C1 and C2 can then not be compared with the report, because both services count as social contact.

Start the devices and try one activity:

```bash
cd /opt/can-my-network/traffic-runner
sudo docker compose build
sudo docker compose up -d
sudo scripts/run-activity.sh student_a_phone --activity phone_check --duration 2m --mix news --seed 1 --profile test --block-id test1
sudo tail -n 1 logs/ground_truth.csv     # ends with "ok"
```

Make the plans. The report's run used the seeds 1 (Ben), 2 (Maria) and 3 (Carl) and started on Sunday, 25 October 2026. With this date you get exactly our plans. A new run has to start in the future, so enter a coming Sunday:

```bash
START='<YYYY-MM-DD>'
cd /opt/can-my-network/scheduler
sudo install -d -m 755 /var/lib/traffic-executor /var/log/traffic-executor
plan() { sudo python3 -m scheduler plan --profile "$1" --seed "$2" --dataset "$3" --start "$START" --days 29 --baseline-days 14 --devices ../traffic-runner/config/devices.csv --out "/var/lib/traffic-executor/$3.csv"; }
plan insomnia-moderate 1 gw_insomnia_a
plan mdd-severe-suicidality 2 gw_mdd_suicidality_a
plan social-anxiety-moderate 3 gw_social_anxiety_a
```

Start the run. It waits for the first activity of each plan and takes 29 days:

```bash
sudo install -m 644 systemd/traffic-executor@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now traffic-executor@gw_insomnia_a traffic-executor@gw_mdd_suicidality_a traffic-executor@gw_social_anxiety_a
```

**From the recordings to Table IV.** After the last day, copy the tables of the ingest and the plans to the laptop and compute the daily values there. Run this in the main folder of the repository. It needs up to 7 GB of memory and takes 10 to 15 minutes per persona:

```bash
GW='<user>@<gateway>'; START='<first day of the run>'; END='<START plus 28 days>'
mkdir -p ~/cmn-data/processed_parquet ~/cmn-data/run
for p in gw_insomnia_a gw_mdd_suicidality_a gw_social_anxiety_a; do
  rsync -a "$GW:/opt/can-my-network/app_pcap_to_dsm5/app/processed_parquet/$p" ~/cmn-data/processed_parquet/
  rsync -a "$GW:/var/lib/traffic-executor/$p.csv" ~/cmn-data/run/
done
python3 -m venv ~/cmn-data/venv
~/cmn-data/venv/bin/pip install 'pandas<3' pyarrow numpy PyYAML
(cd evaluation && ~/cmn-data/venv/bin/python -m evaluation daily --first "$START" --last "$END")
~/cmn-data/venv/bin/python evaluation/run_variants.py evaluation ~/cmn-data/eval
```

The variant `V4-onset` is your own Table IV.

**The personas in the portal.** The portal scores each persona with limits from its own baseline weeks. Compute them from your run, copy them to the gateway and send the days to the portal. `sync-gateway.sh` also needs the Python environment from [frontend/README.md](../frontend/README.md) ("Run it"):

```bash
(cd evaluation && ~/cmn-data/venv/bin/python -m evaluation calibrate --scope personas)
rsync -r --rsync-path="sudo rsync" app_pcap_to_dsm5/app/fasl_config_personas/ "$GW:/opt/can-my-network/app_pcap_to_dsm5/app/fasl_config_personas/"
ssh "$GW" sudo docker restart cmn-portal-v3
frontend/deploy/sync-gateway.sh
```

The personas visit real websites, which change. A new run therefore gives similar numbers, not the same ones.

## 14. Phones away from home

A phone can send its traffic through the gateway with a WireGuard VPN, wherever it is. Your internet line needs a public address, and the home router has to give the gateway a fixed address and forward UDP port 51820 to it.

```bash
sudo apt-get install -y wireguard-tools
sudo install -d -m 700 /etc/wireguard
wg genkey | sudo tee /etc/wireguard/server.key | wg pubkey | sudo tee /etc/wireguard/server.pub
printf '[Interface]\nAddress = 10.42.2.1/24\nListenPort = 51820\nMTU = 1280\nPrivateKey = %s\n' "$(sudo cat /etc/wireguard/server.key)" | sudo tee /etc/wireguard/wg0.conf > /dev/null
sudo chmod 600 /etc/wireguard/server.key /etc/wireguard/wg0.conf
sudo systemctl enable --now wg-quick@wg0
cd /opt/can-my-network/gateway-vpn
sudo install -m 644 dnsmasq-vpn.conf /etc/dnsmasq-vpn.conf
sudo install -m 644 dnsmasq-vpn.default /etc/default/dnsmasq.vpn
sudo systemctl enable --now dnsmasq@vpn
sudo install -D -m 644 tapcap@wg0.override.conf /etc/systemd/system/tapcap@wg0.service.d/override.conf
sudo systemctl daemon-reload
sudo systemctl enable --now tapcap@wg0
```

Install the WireGuard app on the phone and create a tunnel as in [`phone-client.conf.example`](../gateway-vpn/phone-client.conf.example). The app makes the phone's keys, only the public one goes to the gateway:

```bash
PHONE_KEY='<public key of the phone>'
sudo /opt/can-my-network/gateway-vpn/add-phone.sh anna_phone_vpn gw_anna_a 10.42.2.21 "$PHONE_KEY"
```

Check, with the tunnel switched on:

```bash
sudo wg show wg0                        # a recent handshake
sudo ls -lh /var/lib/tapcap/vpn/ready
```

If the public address of your line changes, use a name from DuckDNS instead. That and the portal over the VPN are described in [gateway-vpn/README.md](../gateway-vpn/README.md).

## Names and addresses of your own

These places contain examples instead of our own values:

| What | Where |
| --- | --- |
| Uplink | `define WAN` in `/etc/nftables.conf` (step 3) |
| Hardware address of the access point | `--exclude-mac` in `tapingest.service` (step 7) |
| Address, user and key of the gateway | `frontend/deploy/gateway.env` (step 12) |
| Address of the portal, `cmn-gateway.example.ts.net` | `frontend/deploy/docker-compose.yml`, `frontend/backend/cmn_frontend/orgs.py` (there with `\.` for each dot), and for the VPN `portal-nginx.conf`, `portal-cert.service` and `dnsmasq-vpn.conf` in `gateway-vpn/` |
| Slack and Discord | `traffic-runner/config/accounts.yaml` (step 13) |
| Redirect address for Fitbit | `/etc/default/cmn-wearables` and the OAuth client at Google (step 12) |
| People responsible and contact address | `frontend/web/src/components/StudyInfo.tsx`, `docs/privacy.html` (step 12) |
| Uplink, only with DuckDNS | `gateway-vpn/duckdns-update` |

## Checking the numbers of the report

This works on any computer with Python 3.11 or newer. [`evaluation/report-data/`](../evaluation/report-data) contains the daily values of Ben, Maria and Carl from our run. They are scripted personas, so no real person is in there. Table IV is computed from these values:

```bash
python3 -m venv /tmp/table4-venv
/tmp/table4-venv/bin/pip install 'pandas<3' pyarrow numpy PyYAML
cp -r evaluation/report-data /tmp/table4
/tmp/table4-venv/bin/python evaluation/run_variants.py evaluation /tmp/table4
```

The variant `V4-onset` is the table in the report. The other files in `/tmp/table4` contain the details of each variant.
