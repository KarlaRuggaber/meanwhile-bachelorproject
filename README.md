# Meanwhile

Code for the bachelor project "Can My Network Tell How I Feel? Explainable Depression Indicators from Network Traffic Metadata" by Thierry Suhner and Karla Ruggaber, University of St. Gallen, 2026. Supervisor: Prof. Dr. Bruno Rodrigues.

A mini PC at home records the traffic of registered devices. From the metadata it computes daily metrics and a score for each DSM-5 criterion for depression that a router can observe. The Meanwhile portal shows the results to clinicians and patients, and every flag can be traced back to its days and metrics. This is a research prototype and must not be used for diagnosis.

## Folders

| Folder | Content |
| --- | --- |
| [`gateway/`](gateway/README.md) | The guide for setting up a new mini PC, the capture program and the basic configuration |
| [`app_pcap_to_dsm5/`](app_pcap_to_dsm5/README.md) | CareNet app by Stephan Nef with our changes, and the live ingest (`ingest/`) |
| [`profiles/`](profiles/ProfileStructure.md) | The personas, the activity catalog and the mapping from symptoms to network features |
| [`scheduler/`](scheduler/README.md) | Turns a profile and a seed into a plan with exact start times and runs it |
| [`traffic-runner/`](traffic-runner/README.md) | The simulated devices and the activities they carry out |
| [`peer-vm/`](peer-vm/README.md) | The other side of calls and games |
| [`synthesizer/`](synthesizer/README.md) | Builds new traffic from recorded pieces (not used for the results in the report) |
| [`evaluation/`](evaluation/README.md) | Compares the baseline weeks with the clinical weeks |
| [`frontend/`](frontend/README.md) | The Meanwhile portal with its assistant |
| [`gateway-vpn/`](gateway-vpn/README.md) | Records phones that are away from home |
| `docs/` | The project's website with the demo portal |

## Demo

The portal can be tried in the browser: <https://karlaruggaber.github.io/meanwhile-bachelorproject/demo/>. It shows the three scripted personas Ben, Maria and Carl, no real people. Notes and other changes stay in your own browser.

## Running it yourself

- **Check the numbers of the report:** `evaluation/report-data/` contains the daily values of the three scripted personas, and one script computes Table IV from them. No gateway is needed, see [`gateway/README.md`](gateway/README.md#checking-the-numbers-of-the-report).
- **Set up your own gateway:** [`gateway/README.md`](gateway/README.md) goes from an empty mini PC to a running gateway with the portal, the simulated devices and the VPN. You need your own accounts and keys, for example for Tailscale.

## About this version

This is a snapshot of our working repository at commit `17ff622` (22 December 2026). Its model and evaluation code are the same as when the persona results in the report were computed. [`evaluation/run_variants.py`](evaluation/run_variants.py) produces Table IV of the report from the daily values in [`evaluation/report-data/`](evaluation/report-data).

Some things are left out: the recorded traffic, our working notes, the transcripts of the expert calls and the live demo we showed after the presentation. Addresses, names and accounts that belong to us are replaced by examples such as "Alex". Comments in the code sometimes mention other files in `process/`. These are the working notes, so you will not find them here, only two templates that a test needs.

## Origin and rights

`app_pcap_to_dsm5/` comes from the master's thesis of Stephan Nef and is included with his permission. The rights to it remain with him, see [`ORIGIN.md`](app_pcap_to_dsm5/ORIGIN.md), which also lists what we changed. [`JITSI_ORIGIN.md`](peer-vm/JITSI_ORIGIN.md) describes the part taken from Jitsi.
