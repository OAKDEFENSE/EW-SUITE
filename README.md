# EW Suite

Electronic warfare operator console. A wideband ESM picture built from a spectrum
receiver and a DF / pulse-descriptor channel: emitter detection, tracking,
bearing-only geolocation from ownship motion, signal-library classification and
threat alerting, presented on a spectrum display, track table and tactical map.

The first release runs against a built-in RF environment simulation so the whole
pipeline can be developed and demonstrated without hardware. The simulation sits
behind the same interface a receiver adapter will use (see
`backend/ew_core/simulation.py`), so swapping in real SDR / ESM hardware does not
touch the detector, tracker, classifier, API or console.

```
┌──────────────────────┐      ┌─────────────────────────────────────────┐
│  frontend/           │ WS   │  backend/ (FastAPI, Python 3.11)        │
│  React + TypeScript  │◄─────┤  RfEnvironment ─► detect ─► fuse PDWs   │
│  spectrum · tracks   │ REST │      ─► Tracker (assoc, geo, classify)  │
│  map · alerts        │─────►│      ─► alerts ─► /api, /ws/stream      │
└──────────────────────┘      └─────────────────────────────────────────┘
```

## Quick start

Backend (Python 3.11+, [uv](https://docs.astral.sh/uv/)):

```bash
cd backend
uv sync
uv run python -m ew_core        # API on http://localhost:8000, docs at /docs
```

Frontend (Node 20+):

```bash
cd frontend
npm install
npm run dev                     # console on http://localhost:5173 (proxies to :8000)
```

Or both with Docker:

```bash
docker compose up --build       # console on http://localhost:8080
```

## What you get

- **Spectrum panel**: live trace with detection threshold, scrolling waterfall,
  band presets (VHF/UHF, L/S, C, X, Ku, full 30 MHz–18 GHz) and manual retune.
  Track markers sit on their frequency; click one to select it.
- **Emitter track table**: ID, status (tentative / confirmed / lost), frequency,
  bandwidth, power, bearing, PRI, PW, identification, threat, confidence, fix quality.
  Sorted threat-first.
- **Tactical map**: ownship with trail, DF bearing lines coloured by threat,
  geolocation fixes with error circles, optional terrain shading and a coverage heat
  map showing where a selected emitter is detectable at a chosen receiver altitude.
- **Terrain-aware propagation**: free-space loss plus 4/3-Earth curvature and single
  knife-edge diffraction over a sampled terrain profile. Terrain comes from a flat model,
  a built-in synthetic coastline, or real SRTM / ASTER `.hgt` tiles.
- **Capture source**: run a recorded multichannel I/Q capture through the whole pipeline
  instead of the simulation. `EW_CAPTURE=/path.npy` with `EW_CAPTURE_FS`,
  `EW_CAPTURE_CENTRE_HZ` and `EW_CAPTURE_GEOM` makes the capture the receiver: spectrum from
  channel 0, detections, and a bearing per detection estimated from the recorded channels.
  Frames are labelled `capture` and the console shows a banner. Levels are dBFS plus a stated
  offset, there is no pulse measurement, and the platform is static, so it demonstrates the
  processing chain on real samples rather than a calibrated receiver.
  `python -m ew_core.capture out.npy` writes a synthetic capture for trying the path.
- **Direction finding from array samples**: bearings are estimated, not assumed. `df.py`
  takes a multichannel snapshot matrix from an antenna array (ULA or UCA geometry) and runs
  MUSIC, a Bartlett beamformer or a two-element interferometer. The simulated receiver
  synthesises the samples a five-element circular array would see for each visible signal
  and calls the same estimator a hardware adapter would. Bearings that another direction
  explains about as well (linear-array mirror, grating lobe) are flagged ambiguous and
  kept out of geolocation; the track shows how many were rejected.
- **Multi-node fusion**: other sensor nodes post bearings (`POST /api/nodes/{id}/report`,
  with their position, time and clock source). Each tick the tracker triangulates every
  track from its latest own bearing plus matching unambiguous bearings from fresh reports,
  and a multi-node fix replaces the own-platform fix when it is tighter. Fixes say which
  method and nodes produced them. `EW_REMOTE_NODES="node-2:lat,lon,alt;..."` runs simulated
  fixed nodes on the same scenario, labelled simulated, for demonstrations.
- **TDOA**: when three or more nodes with declared clock quality (GNSS, PTP, or a stated
  uncertainty) report a time of arrival on the same signal, the tracker solves the
  hyperbolic fix by weighted Gauss-Newton, seeded by the bearing fix, and keeps it when it
  is tighter than the bearing solution. Nodes on free-running system clocks do not take part.
  The simulation stamps arrivals with a declared 30 ns clock error.
- **Emitter EIRP estimation**: once a track is geolocated, its peak received power and
  the modelled path loss give an EIRP estimate and a line-of-sight flag, which drive the
  coverage map.
- **Own links with interference**: each scenario carries a blue-force network (ground
  station, UAS, relay, the aircraft's own data link). Every tick each link gets a terrain-
  aware signal, thermal noise and in-band interference from any geolocated ESM track whose
  band overlaps it, scaled by bandwidth overlap, giving a SINR margin and an ok / marginal /
  failed state with alerts on transitions. In-band emitters without a fix are flagged as
  unlocated. The links panel shows it all; the map draws blue nodes and status-coloured
  link lines.
- **Relay placement**: for any link, a raster of the minimum two-hop margin at every
  candidate relay position (interference at the relay included) with the best site marked.
- **Jammer recognition**: a wideband-CW library entry classifies barrage jammers; the
  littoral scenario brings one up after 45 s so the UAS command uplink can be watched
  failing and the relay sites recomputed.
- **Signal library as data**: 17 notional entries ship as JSON; operators load their own
  with `EW_LIBRARY=/path.json` or import and export from the console at runtime, with
  schema and consistency validation. Format in `backend/library/README.md`.
- **Radar detectability**: for a geolocated radar, a two-way link budget with a chosen target
  cross-section gives the echo SNR margin at every point, drawn as a *Detect* overlay beside
  the one-way coverage map. The radar receiver is unknown to ESM, so gain, noise figure,
  bandwidth (1 / pulse width when measured), integrated pulses and required SNR are stated
  assumptions, echoed in the result and shown in the legend. The route tool can score on the
  same basis by giving it a cross-section.
- **Route exposure**: press *Route* and click waypoints on the map. The route is sampled
  every 500 m and scored against every geolocated radar with an EIRP estimate using the same
  terrain-aware propagation as the coverage map: exposed legs draw red, and the panel gives
  the exposed fraction and time per emitter, threat-weighted. It is a one-way illumination
  footprint, not a radar detection calculation, and the console says so.
- **KMZ export**: one click on the map writes the current picture for Google Earth or ATAK:
  ownship, every track's fix, error circle and line of bearing coloured by threat, the blue
  network with link states, and the selected emitter's coverage raster as a ground overlay.
  The document names its data source (simulation, live or replay) so the file says what it
  is wherever it ends up.
- **Track detail**: smoothed parameters, PRF, library match notes, geolocation,
  range to fix.
- **Alerts**: new emitter, threat, geolocation fix, track lost, system. High threats
  also raise a banner.
- **Scenarios**: `littoral_patrol` (default, includes a fire control lock) and
  `quiet_range` (training). Switch from the status bar.
- **Scenario files**: any scenario (route, emitters, blue network, noise floor) is a JSON
  document. Export a built-in one from the console, edit it and import it back, or drop
  files in `EW_SCENARIOS_DIR` to load at start-up. Validated against a published schema
  (`/api/scenarios/schema`); starter file in `backend/scenarios/example-scenario.json`.
- **Authentication and roles**: set `EW_OPERATOR_TOKEN` and/or `EW_VIEWER_TOKEN` and every
  API call and the state stream require a bearer token. Operators control the receiver,
  scenarios, blue network, recordings and replay; viewers read the picture and download
  exports. With neither set the core is open for development and `/api/health` says so. The
  console asks for the token when the core refuses it and keeps it for the browser tab.
- **Recording and replay**: press ● REC to write the stream to a JSON Lines file on the
  server (gzip by default); open *files ▸* to list recordings and replay one with pause,
  seek and 0.5–8× speed. Every frame carries a `source` label (`simulation`, `live` or
  `replay`) and the console shows a fixed REPLAY banner while replaying, so recorded data
  is never shown as live. `python -m ew_core.record` writes a recording headlessly.
- **Batch evaluation against simulation truth**: `python -m ew_core.evaluate --trials 10
  --duration 120 --jitter-m 2000` runs the pipeline headlessly over seeds (noise, DF error,
  pulse jitter, optional random emitter placement) and scores every simulated emitter:
  detection rate and latency, classification accuracy, geolocation rate, fix error against
  the truth position, and whether the reported error radius actually contained it. False
  confirmed tracks are counted. Output is a text table plus optional JSON and CSV, every row
  labelled `simulation`.

## Repository layout

| Path | Contents |
| --- | --- |
| `backend/ew_core/models.py` | Pydantic models shared by the pipeline and API |
| `backend/ew_core/simulation.py` | Scenarios, emitters, ownship route, spectrum + PDW synthesis |
| `backend/ew_core/detector.py` | Energy detection and PDW fusion |
| `backend/ew_core/tracker.py` | Association, smoothing, aging, geolocation, reclassification |
| `backend/ew_core/classifier.py` / `library.py` | Signal-library matching; library loading, validation, import/export |
| `backend/ew_core/data/default_library.json` | The shipped signal library (notional, unclassified) |
| `backend/library/` | Library file format documentation and an example import |
| `backend/ew_core/geo.py` | Geodesy and least-squares bearing triangulation |
| `backend/ew_core/terrain.py` | Elevation models: flat, synthetic coast, `.hgt` tile reader |
| `backend/ew_core/propagation.py` | Terrain-aware path loss and vectorised coverage grids |
| `backend/ew_core/links.py` | Blue-force link budgets, interference from the ESM picture, relay-site grids |
| `backend/ew_core/engine.py` | Tick loop orchestration and alerting |
| `backend/ew_core/api.py` | REST + WebSocket service |
| `frontend/src/components/` | Console panels |
| `frontend/src/state/store.ts` | Console state reducer and track ordering |
| `frontend/src/lib/` | Types mirrored from the backend, formatting, geodesy, stream client |

## API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/health` | Liveness, version, scenario, tick rate |
| GET | `/api/node` | Node identity and clock source / uncertainty |
| GET | `/api/state` | Full engine state (receiver, ownship, spectrum, tracks, alerts) |
| GET | `/api/tracks`, `/api/tracks/{id}` | Emitter tracks |
| GET | `/api/alerts` | Last 200 alerts |
| GET | `/api/library` | Signal library |
| GET | `/api/library/export`, `/api/library/schema` | Library download and JSON Schema |
| POST | `/api/library/import` | Merge or replace the live library from a JSON document |
| GET | `/api/scenarios`, POST `/api/scenarios/{name}/load` | Scenario catalogue and switch |
| GET | `/api/scenarios/schema`, `/api/scenarios/{name}/export` | Scenario JSON Schema and document download |
| POST | `/api/scenarios/import` | Add a scenario document to the catalogue (`load: true` switches to it) |
| GET / PUT | `/api/receiver` | Tuned band, bin count, detection threshold |
| GET | `/api/terrain`, `/api/terrain/elevation`, `/api/terrain/grid` | Terrain model, point elevation, elevation raster |
| POST | `/api/coverage` | Received-power raster for an arbitrary transmitter |
| GET | `/api/tracks/{id}/coverage` | Coverage raster for a geolocated track using its estimated EIRP |
| GET / PUT | `/api/blue` | Blue-force network (nodes and links); PUT replaces it |
| GET | `/api/links` | Current link budgets and states |
| GET | `/api/links/{id}/relay-grid` | Two-hop margin raster for candidate relay sites |
| GET | `/api/nodes`, POST `/api/nodes/{id}/report` | Remote sensor nodes and their bearing reports |
| GET | `/api/tracks/{id}/detectability` | Echo SNR margin raster for a target of `rcs_m2` under stated radar assumptions |
| POST | `/api/routes/exposure` | Score a planned route (waypoints, altitude, speed) against located emitters |
| GET | `/api/export/kmz` | KMZ of the current picture; `coverage_track=<id>` adds a coverage overlay |
| GET | `/api/recording`, POST `/api/recording/start`, `/api/recording/stop` | Recorder status and control |
| GET | `/api/recordings` | Recordings on the server with scenario, length, frame count |
| GET | `/api/replay`, POST `/api/replay/start`, `/api/replay/control`, `/api/replay/stop` | Replay a recording (`playing`, `speed`, `seek_s`); live writes return 409 while replaying |
| WS | `/ws/stream` | `state` message every tick (5 Hz default) with `new_alerts` |

## Development

```bash
cd backend  && uv run ruff check . && uv run pytest
cd frontend && npm run typecheck && npm test && npm run build
```

CI runs the same on every push and pull request (`.github/workflows/ci.yml`).

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `EW_SCENARIO` | `littoral_patrol` | Scenario loaded at start |
| `EW_TICK_HZ` | `5` | Engine / stream rate |
| `EW_SEED` | unset | Fix the simulation RNG seed |
| `EW_LIBRARY` | shipped set | Path to a JSON signal library to load at startup |
| `EW_TERRAIN` | `synthetic` | `flat`, `synthetic`, or `hgt:/path/to/tiles` for real elevation data |
| `EW_RECORDINGS_DIR` | `recordings` | Where recordings are written and listed from |
| `EW_OPERATOR_TOKEN` | unset | Bearer token granting the operator role (all endpoints) |
| `EW_VIEWER_TOKEN` | unset | Bearer token granting the viewer role (reads and the stream only) |
| `EW_CAPTURE` | unset | Multichannel `.npy` capture to use as the receiver source |
| `EW_CAPTURE_FS`, `EW_CAPTURE_CENTRE_HZ` | required with `EW_CAPTURE` | Sample rate and centre frequency of the capture |
| `EW_CAPTURE_GEOM` | `uca:5:half` | Array geometry of the capture's channels (`ula:N:D`, `uca:N:R`, `...:half`) |
| `EW_CAPTURE_POSITION` | `0,0,0,0` | Static platform `lat,lon,alt_m,heading` |
| `EW_CAPTURE_LOOP` | `1` | Loop the capture (`0` stops at the end) |
| `EW_CAPTURE_OFFSET_DB` | `0` | Calibration offset added to dBFS levels |
| `EW_CAPTURE_SYNTHETIC` | `0` | Mark the capture as generated, shown in the banner |
| `EW_REMOTE_NODES` | unset | Simulated fixed sensor nodes, `id:lat,lon[,alt];...` |
| `EW_SCENARIOS_DIR` | unset | Directory of scenario JSON files added to the catalogue at start-up |
| `EW_PORT` | `8000` | Backend port |
| `EW_CORS_ORIGINS` | `*` | Comma-separated allowed origins |
| `EW_NODE_ID` | `node-1` | Sensor node identity stamped on tracks, alerts and log records |
| `EW_EVENT_LOG` | unset | Append every alert, with the track snapshot behind it, to this JSON Lines file |
| `VITE_TILE_URL` | OpenStreetMap | Map tile template; point at a local server for offline use |

## Terrain data

The default synthetic terrain reproduces the North Sea geometry of the built-in scenarios
(coast running north-north-west, coastal plain, hills inland) so terrain shadowing can be
seen without downloads. For real terrain, place `.hgt` tiles (SRTM 1 or 3 arc-second,
or ASTER GDEM converted to `.hgt`) named like `N55W002.hgt` in a directory and start the
backend with `EW_TERRAIN=hgt:/path/to/tiles`. Missing tiles read as sea level.

## Roadmap

- Hardware receiver adapter (SoapySDR / vendor ESM API) implementing the
  `acquire()` contract live, as `capture.py` does from a file.
- FDOA and TDOA/FDOA hybrid for moving nodes.
- Token rotation and per-user identities on top of the two-role scheme.
