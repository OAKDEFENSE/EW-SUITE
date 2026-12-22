# EW Suite – guidance for Claude Code

## What this is
Electronic warfare operator console: `backend/` (Python 3.11, FastAPI, numpy) runs an ESM
pipeline (simulated receiver → detector → tracker/geolocation/classifier → alerts → REST+WS);
`frontend/` (Vite, React 19, TypeScript, Leaflet) is the console. See README.md for layout.

## Commands
- Backend: `cd backend && uv sync && uv run pytest && uv run ruff check . && uv run ruff format --check .`
- Backend dev server: `uv run python -m ew_core` (port 8000, `/docs` for OpenAPI)
- Frontend: `cd frontend && npm install && npm run typecheck && npm test && npm run build`
- Frontend dev server: `npm run dev` (port 5173, proxies `/api` and `/ws` to 8000)

## Conventions
- `backend/ew_core/models.py` and `frontend/src/lib/types.ts` mirror each other. Change both.
- Keep the pipeline hardware-agnostic: anything that talks to a receiver lives behind the
  `acquire(receiver, time) -> (SpectrumFrame, list[PulseDescriptor])` contract in
  `simulation.py`. Detector, tracker, classifier and API must not know about the simulation.
- Bearings come only from `df.py` (`estimate_aoa` on an `(n_elements, n_snapshots)` complex
  matrix). The simulation synthesises array samples and calls it; a hardware adapter does the
  same with real samples. Never write a bearing from geometry into a descriptor outside the
  explicit `df_setup=None` fallback. Ambiguous bearings carry `bearing_ambiguous=True` and
  are never used for geolocation.
- Remote nodes speak `NodeReport` (position, time, clock, bearings). `Tracker.fuse_remote`
  is the only place remote bearings meet local tracks; `SimulatedNode` in `simulation.py`
  produces the same message from synthesised samples and is always flagged simulated.
  Times of arrival feed `geo.tdoa_fix` only from nodes whose clock quality is declared;
  a `system` clock with no uncertainty never enters a TDOA solution.
- Propagation lives in `propagation.py` on top of a `Terrain` from `terrain.py`; both are
  vectorised over numpy arrays so coverage grids are computed in one call. Emitter `alt_m`
  in scenarios is height above ground; ownship altitude is MSL.
- Blue-force link budgets live in `links.py`; interference comes only from geolocated
  tracks with an EIRP estimate (never from simulation truth), so the console reflects what
  the ESM picture actually knows.
- `capture.py` is the second receiver adapter: a recorded multichannel I/Q file behind the
  same `acquire()` contract, labelled `capture`, with bearings from `df.py` on the recorded
  channels. Keep it free of simulation truth.
- Every state frame carries `source` (`simulation` | `live` | `replay` | `capture`). Recording and
  replay live in `recorder.py`; replayed frames are relabelled `replay` and the console
  shows a banner. Never emit recorded, generated or simulated data labelled `live`.
- `evaluate.py` scores the pipeline against simulation truth (`SimEmitter.truth_class`,
  positions). Keep truth on the simulation side only; detector, tracker and classifier never
  see it. Evaluation output is always labelled `simulation`.
- Scenarios are data too: `scenarios.py` defines the JSON document, validates it and builds
  `simulation.Scenario` objects from it. Built-ins stay in `simulation.build_scenarios` and
  must round-trip through the document format (tested).
- The signal library is data: `backend/ew_core/data/default_library.json`, loaded and
  validated by `library.py`. Add or change entries there, not in Python. Entries are notional
  and unclassified. Do not add real system parameters. Format: `backend/library/README.md`.
- `auth.py` holds the only authentication logic. Every `/api` route except health declares
  `dependencies=READ` or `WRITE`; a new GET takes READ, anything that changes state takes
  WRITE. The WebSocket takes the token as `?token=`.
- Pure logic (geo, detector, tracker, classifier, store reducer, formatters) gets unit tests.
  UI components are exercised via typecheck and build only.
- Ruff (line length 100) for Python; TypeScript strict mode for the frontend.
- Frequencies are stored in Hz as floats, times as epoch seconds, bearings as true degrees
  0–360, positions as WGS-84 lat/lon.
