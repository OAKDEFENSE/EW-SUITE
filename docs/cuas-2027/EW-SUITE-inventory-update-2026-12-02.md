# EW-SUITE inventory update, 2 December 2026

Addendum to `CUAS-2027-Sandbox-inventory-and-8-Dec-plan.pdf`, section "Inventory:
EW-SUITE against the same requirements". The PDF describes the branch at commit 4a3bae6.
This note records what changed afterwards on the same branch, so the PDF does not need to
be regenerated. Everything below still runs on the simulated receiver only; nothing here
has touched real recordings, real hardware or more than one live node.

| Req | PDF status | Status now | What changed |
|---|---|---|---|
| RF-5 Detection message | Exists but needs changes: no node id or clock quality | Exists but needs changes | Every track carries `node_ids` (contributing sensors) and every alert a `node_id`. `GET /api/node` and the state stream report node identity, clock source and clock uncertainty (`EW_NODE_ID`). The only clock source in use is `simulation`; `gnss` and `ptp` are defined in the schema but nothing produces them. |
| FU-2 Geolocation with uncertainty | Exists but needs changes: single platform over time; four fixed nodes a small change | Exists but needs changes | `geo.triangulate(..., time_ordered=False)` accepts simultaneous bearings from fixed nodes in any order. Tested with four fixed nodes on a 3 km square: under 50 m error with perfect bearings for every node ordering, and the reported radius covers the truth in 85-90 % of runs with 2° bearing noise. The residual noise estimate now divides by degrees of freedom, which matters with only four bearings. The engine still feeds bearings from one moving platform: no node-to-node transport exists. No TDOA. |
| OP-1 Operator screen | No contributing-sensor list, no node health | Exists but needs changes | Status bar shows node id and clock source; track detail lists contributing sensors. Still no node health. |
| EV-1 Logging | Missing: alerts in memory only | Exists but needs changes | `EW_EVENT_LOG=/path/events.jsonl` appends one JSON record per alert, with the track snapshot behind it, node id and clock quality, plus a `session_start` record. No spectrum or raw detection logging. |
| EV-2, EV-3 Metrics, replay | Missing | Missing | Unchanged. |
| RF-3 Wi-Fi separation | Missing | Missing | Not attempted. The classifier works on centre frequency and occupied bandwidth only, and a 20 MHz Wi-Fi channel and a 20 MHz drone OFDM link are identical on both. Separating them needs time-domain features (burst timing, frame structure) from real I/Q, which this pipeline does not ingest. Adding a Wi-Fi library entry would only move the error. |

Rows not listed are unchanged from the PDF.

Test counts after this change: backend 80 passed (72 in the PDF), frontend 21 passed (20).

Claims register impact: none of the "safe to claim" lines change. "Multi-node fusion"
stays in "not safe to claim"; the solver can take fixed-node bearings, but no multi-node
system exists.
