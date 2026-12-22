"""HTTP + WebSocket API for the EW console."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel

from . import __version__
from .auth import AuthConfig, Role, require_role, websocket_role
from .capture import CaptureError, CaptureReceiver
from .engine import Engine
from .kmz import build_kmz
from .library import (
    LibraryError,
    dump_library,
    library_schema,
    load_library_file,
    merge_library,
    parse_library,
)
from .models import (
    Alert,
    BlueNetwork,
    CoverageGrid,
    CoverageRequest,
    DetectabilityGrid,
    EmitterTrack,
    EngineState,
    GridBounds,
    LinkStatus,
    NodeInfo,
    NodeReport,
    Position,
    RadarAssumptions,
    ReceiverConfig,
    RecordingInfo,
    RecordingStatus,
    RelayGrid,
    RemoteNodeStatus,
    ReplayStatus,
    RouteExposure,
    RouteExposureRequest,
    ScenarioInfo,
    SignalLibraryEntry,
    TerrainGrid,
    TerrainInfo,
)
from .recorder import (
    Player,
    Recorder,
    Recording,
    RecordingError,
    default_name,
    list_recordings,
    safe_name,
)
from .scenarios import (
    ScenarioDoc,
    ScenarioError,
    dump_scenario,
    load_scenario_dir,
    parse_scenario,
    scenario_schema,
    scenario_to_doc,
)

log = logging.getLogger("ew_core.api")

TICK_HZ = float(os.environ.get("EW_TICK_HZ", "5"))


class Health(BaseModel):
    status: str
    version: str
    scenario: str
    tick_hz: float
    auth: bool
    role: Role | None = None


class ReceiverUpdate(BaseModel):
    start_hz: float | None = None
    stop_hz: float | None = None
    n_bins: int | None = None
    detection_threshold_db: float | None = None


class LibraryImport(BaseModel):
    """Body of POST /api/library/import: a library document or bare entry list, plus mode."""

    library: Any
    mode: Literal["replace", "merge"] = "merge"


class LibraryImportResult(BaseModel):
    mode: Literal["replace", "merge"]
    imported: int
    total: int
    ids: list[str]


class ScenarioImport(BaseModel):
    """Body of POST /api/scenarios/import: a scenario document, optionally loaded at once."""

    scenario: Any
    load: bool = True


class RecordingStart(BaseModel):
    name: str | None = None


class ReplayStart(BaseModel):
    name: str
    speed: float = 1.0


class ReplayControl(BaseModel):
    playing: bool | None = None
    speed: float | None = None
    seek_s: float | None = None


class Broadcaster:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()

    async def send(self, payload: dict) -> None:
        dead: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_json(payload)
            except Exception:  # noqa: BLE001 - any failure means the socket is gone
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)


def _step(app: FastAPI, dt: float) -> dict[str, Any]:
    """Advance one tick and return the stream payload.

    In replay the engine is paused and frames come from the player, already labelled
    ``source="replay"``. Live frames are written to the recorder when one is active.
    """
    player: Player | None = app.state.player
    if player is not None:
        data, new_alerts = player.advance(dt)
        return {"type": "state", "data": data, "new_alerts": new_alerts}
    engine: Engine = app.state.engine
    alerts = engine.tick(dt)
    data = engine.state().model_dump(mode="json")
    new_alerts = [a.model_dump(mode="json") for a in alerts]
    rec: Recorder | None = app.state.recorder
    if rec is not None:
        rec.write(data, new_alerts)
    return {"type": "state", "data": data, "new_alerts": new_alerts}


def _current_payload(app: FastAPI) -> dict[str, Any]:
    """The frame a newly connected client should see, without advancing anything."""
    player: Player | None = app.state.player
    if player is not None:
        data, _ = player.advance(0.0)
        return {"type": "state", "data": data, "new_alerts": []}
    engine: Engine = app.state.engine
    return {"type": "state", "data": engine.state().model_dump(mode="json"), "new_alerts": []}


async def _run_loop(app: FastAPI) -> None:
    bc: Broadcaster = app.state.broadcaster
    dt = 1.0 / TICK_HZ
    try:
        while True:
            started = asyncio.get_running_loop().time()
            payload = _step(app, dt)
            if bc.clients:
                await bc.send(payload)
            elapsed = asyncio.get_running_loop().time() - started
            await asyncio.sleep(max(0.0, dt - elapsed))
    except asyncio.CancelledError:
        pass


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    scenario = os.environ.get("EW_SCENARIO", "littoral_patrol")
    seed_env = os.environ.get("EW_SEED")
    library_path = os.environ.get("EW_LIBRARY")
    library = load_library_file(library_path) if library_path else None
    capture = None
    capture_path = os.environ.get("EW_CAPTURE")
    if capture_path:
        pos = [float(v) for v in os.environ.get("EW_CAPTURE_POSITION", "0,0,0,0").split(",")]
        pos += [0.0] * (4 - len(pos))
        try:
            capture = CaptureReceiver(
                capture_path,
                fs=float(os.environ["EW_CAPTURE_FS"]),
                centre_hz=float(os.environ["EW_CAPTURE_CENTRE_HZ"]),
                geometry=os.environ.get("EW_CAPTURE_GEOM", "uca:5:half"),
                position=Position(lat=pos[0], lon=pos[1], alt_m=pos[2]),
                heading_deg=pos[3],
                loop=os.environ.get("EW_CAPTURE_LOOP", "1") == "1",
                calibration_offset_db=float(os.environ.get("EW_CAPTURE_OFFSET_DB", "0")),
                synthetic=os.environ.get("EW_CAPTURE_SYNTHETIC", "0") == "1",
            )
        except (KeyError, ValueError, CaptureError) as exc:
            raise RuntimeError(f"EW_CAPTURE: {exc}") from exc
        log.info("capture source %s (%d channels)", capture_path, capture.n_ch)
    sim_nodes: list[tuple[str, Position]] = []
    for spec in filter(None, os.environ.get("EW_REMOTE_NODES", "").split(";")):
        try:
            node_id, coords = spec.split(":")
            lat, lon, *rest = (float(v) for v in coords.split(","))
        except ValueError as exc:
            raise RuntimeError(f"EW_REMOTE_NODES: bad entry {spec!r}") from exc
        sim_nodes.append(
            (node_id.strip(), Position(lat=lat, lon=lon, alt_m=rest[0] if rest else 0.0))
        )
    app.state.engine = Engine(
        scenario,
        capture=capture,
        simulated_nodes=sim_nodes,
        seed=int(seed_env) if seed_env else None,
        terrain=os.environ.get("EW_TERRAIN", "synthetic"),
        library=library,
        node_id=os.environ.get("EW_NODE_ID", "node-1"),
        event_log=os.environ.get("EW_EVENT_LOG") or None,
    )
    if library_path:
        log.info("signal library loaded from %s (%d entries)", library_path, len(library or []))
    scenarios_dir = os.environ.get("EW_SCENARIOS_DIR")
    if scenarios_dir:
        for doc in load_scenario_dir(scenarios_dir):
            app.state.engine.add_scenario(doc)
            log.info("scenario %s loaded from %s", doc.name, scenarios_dir)
    app.state.broadcaster = Broadcaster()
    app.state.recordings_dir = Path(os.environ.get("EW_RECORDINGS_DIR", "recordings"))
    app.state.recorder = None
    app.state.player = None
    task = asyncio.create_task(_run_loop(app))
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        rec: Recorder | None = app.state.recorder
        if rec is not None:
            rec.close()
        app.state.engine.close()


def create_app(auth: AuthConfig | None = None) -> FastAPI:
    app = FastAPI(title="EW Suite core", version=__version__, lifespan=lifespan)
    app.state.auth = auth if auth is not None else AuthConfig.from_env()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=os.environ.get("EW_CORS_ORIGINS", "*").split(","),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def engine() -> Engine:
        return app.state.engine

    def viewer(request: Request) -> Role:
        return require_role(app.state.auth, request, Role.VIEWER)

    def operator(request: Request) -> Role:
        return require_role(app.state.auth, request, Role.OPERATOR)

    # Every /api route except health needs at least the viewer role; writes need operator.
    READ = [Depends(viewer)]
    WRITE = [Depends(operator)]

    def require_live() -> None:
        if app.state.player is not None:
            raise HTTPException(
                status_code=409, detail="replay active: stop the replay to change the live picture"
            )

    def recording_path(name: str) -> Path:
        try:
            safe = safe_name(name)
        except RecordingError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return app.state.recordings_dir / safe

    def recording_status() -> RecordingStatus:
        rec: Recorder | None = app.state.recorder
        if rec is None:
            return RecordingStatus(recording=False)
        return RecordingStatus(
            recording=True,
            name=rec.path.name,
            frames=rec.frames,
            bytes=rec.bytes,
            started=rec.created,
        )

    @app.get("/api/health", response_model=Health)
    def health(request: Request) -> Health:
        cfg: AuthConfig = app.state.auth
        header = request.headers.get("authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else None
        return Health(
            status="ok",
            version=__version__,
            scenario=engine().scenario_name,
            tick_hz=TICK_HZ,
            auth=cfg.enabled,
            role=cfg.role_for(token) if cfg.enabled else Role.OPERATOR,
        )

    @app.get("/api/node", response_model=NodeInfo, dependencies=READ)
    def node() -> NodeInfo:
        return engine().node

    @app.get("/api/nodes", response_model=list[RemoteNodeStatus], dependencies=READ)
    def nodes() -> list[RemoteNodeStatus]:
        return engine().node_statuses()

    @app.post("/api/nodes/{node_id}/report", response_model=RemoteNodeStatus, dependencies=WRITE)
    def node_report(node_id: str, report: NodeReport) -> RemoteNodeStatus:
        if report.node_id != node_id:
            raise HTTPException(status_code=422, detail="node_id in path and body differ")
        if node_id in engine()._simulated_ids:
            raise HTTPException(status_code=409, detail="that node id is simulated here")
        try:
            return engine().ingest_report(report)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/state", response_model=EngineState, dependencies=READ)
    def state() -> EngineState:
        return EngineState.model_validate(_current_payload(app)["data"])

    @app.get("/api/tracks", response_model=list[EmitterTrack], dependencies=READ)
    def tracks() -> list[EmitterTrack]:
        return engine().tracks

    @app.get("/api/tracks/{track_id}", response_model=EmitterTrack, dependencies=READ)
    def track(track_id: str) -> EmitterTrack:
        t = engine().tracker.get(track_id)
        if t is None:
            raise HTTPException(status_code=404, detail="track not found")
        return t

    @app.get("/api/alerts", response_model=list[Alert], dependencies=READ)
    def alerts() -> list[Alert]:
        return list(engine().alerts)

    @app.get("/api/library", response_model=list[SignalLibraryEntry], dependencies=READ)
    def library() -> list[SignalLibraryEntry]:
        return engine().library

    @app.get("/api/library/schema", dependencies=READ)
    def library_schema_endpoint() -> dict[str, Any]:
        return library_schema()

    @app.get("/api/library/export", dependencies=READ)
    def library_export() -> Response:
        return Response(
            content=dump_library(engine().library),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="ew-signal-library.json"'},
        )

    @app.post("/api/library/import", response_model=LibraryImportResult, dependencies=WRITE)
    def library_import(body: LibraryImport) -> LibraryImportResult:
        require_live()
        try:
            incoming = parse_library(body.library)
            merged = merge_library(engine().library, incoming, body.mode)
        except LibraryError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        engine().set_library(merged)
        return LibraryImportResult(
            mode=body.mode,
            imported=len(incoming),
            total=len(merged),
            ids=[e.id for e in incoming],
        )

    @app.get("/api/scenarios", response_model=list[ScenarioInfo], dependencies=READ)
    def scenarios() -> list[ScenarioInfo]:
        return engine().list_scenarios()

    @app.get("/api/scenarios/schema", dependencies=READ)
    def scenarios_schema() -> dict[str, Any]:
        return scenario_schema()

    @app.post("/api/scenarios/import", response_model=ScenarioInfo, dependencies=WRITE)
    def scenarios_import(body: ScenarioImport) -> ScenarioInfo:
        require_live()
        try:
            doc: ScenarioDoc = parse_scenario(body.scenario)
        except ScenarioError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        info = engine().add_scenario(doc)
        if body.load:
            engine().load_scenario(doc.name)
        return info

    @app.get("/api/scenarios/{name}/export", dependencies=READ)
    def scenario_export(name: str) -> Response:
        sc = engine().scenarios.get(name)
        if sc is None:
            raise HTTPException(status_code=404, detail="unknown scenario")
        return Response(
            content=dump_scenario(scenario_to_doc(sc)),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{name}.json"'},
        )

    @app.post("/api/scenarios/{name}/load", response_model=EngineState, dependencies=WRITE)
    def load_scenario(name: str) -> EngineState:
        require_live()
        try:
            engine().load_scenario(name)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="unknown scenario") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return engine().state()

    @app.get("/api/receiver", response_model=ReceiverConfig, dependencies=READ)
    def receiver() -> ReceiverConfig:
        return engine().receiver

    @app.put("/api/receiver", response_model=ReceiverConfig, dependencies=WRITE)
    def set_receiver(update: ReceiverUpdate) -> ReceiverConfig:
        require_live()
        current = engine().receiver
        merged = current.model_copy(update=update.model_dump(exclude_none=True))
        try:
            return engine().set_receiver(ReceiverConfig.model_validate(merged.model_dump()))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/terrain", response_model=TerrainInfo, dependencies=READ)
    def terrain() -> TerrainInfo:
        return engine().terrain_info()

    @app.get("/api/terrain/elevation", dependencies=READ)
    def terrain_elevation(lat: float, lon: float) -> dict[str, float]:
        return {"lat": lat, "lon": lon, "elevation_m": engine().propagation.ground_m(lat, lon)}

    @app.get("/api/terrain/grid", response_model=TerrainGrid, dependencies=READ)
    def terrain_grid(
        south: float,
        west: float,
        north: float,
        east: float,
        n: int = Query(default=120, ge=10, le=300),
    ) -> TerrainGrid:
        try:
            return engine().terrain_grid(
                GridBounds(south=south, west=west, north=north, east=east), n
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/coverage", response_model=CoverageGrid, dependencies=WRITE)
    def coverage(req: CoverageRequest) -> CoverageGrid:
        return engine().coverage(req)

    @app.get("/api/tracks/{track_id}/coverage", response_model=CoverageGrid, dependencies=READ)
    def track_coverage(
        track_id: str,
        rx_alt_m: float | None = Query(default=None, ge=0),
        rx_alt_ref: str = Query(default="agl", pattern="^(agl|msl)$"),
        radius_km: float = Query(default=60.0, gt=1.0, le=300.0),
        n: int = Query(default=80, ge=10, le=120),
    ) -> CoverageGrid:
        try:
            grid = engine().track_coverage(
                track_id, rx_alt_m=rx_alt_m, rx_alt_ref=rx_alt_ref, radius_km=radius_km, n=n
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="track not found") from exc
        if grid is None:
            raise HTTPException(status_code=409, detail="track has no geolocation fix yet")
        return grid

    @app.get(
        "/api/tracks/{track_id}/detectability", response_model=DetectabilityGrid, dependencies=READ
    )
    def track_detectability(
        track_id: str,
        rcs_m2: float = Query(default=1.0, gt=0.0, le=1e5),
        target_alt_m: float | None = Query(default=None, ge=0),
        target_alt_ref: str = Query(default="agl", pattern="^(agl|msl)$"),
        radius_km: float = Query(default=60.0, gt=1.0, le=300.0),
        n: int = Query(default=80, ge=10, le=120),
        rx_gain_dbi: float | None = Query(default=None),
        noise_figure_db: float | None = Query(default=None, ge=0),
        bandwidth_hz: float | None = Query(default=None, gt=0),
        n_pulses: int | None = Query(default=None, ge=1),
        required_snr_db: float | None = Query(default=None),
    ) -> DetectabilityGrid:
        overrides = {
            k: v
            for k, v in {
                "rx_gain_dbi": rx_gain_dbi,
                "noise_figure_db": noise_figure_db,
                "bandwidth_hz": bandwidth_hz,
                "n_pulses": n_pulses,
                "required_snr_db": required_snr_db,
            }.items()
            if v is not None
        }
        try:
            grid = engine().track_detectability(
                track_id,
                rcs_m2=rcs_m2,
                target_alt_m=target_alt_m,
                target_alt_ref=target_alt_ref,
                radius_km=radius_km,
                n=n,
                assumptions=RadarAssumptions(**overrides) if overrides else None,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="track not found") from exc
        if grid is None:
            raise HTTPException(status_code=409, detail="track has no geolocation fix yet")
        return grid

    @app.get("/api/blue", response_model=BlueNetwork, dependencies=READ)
    def blue() -> BlueNetwork:
        return engine().blue

    @app.put("/api/blue", response_model=BlueNetwork, dependencies=WRITE)
    def set_blue(network: BlueNetwork) -> BlueNetwork:
        require_live()
        return engine().set_blue(network)

    @app.post("/api/routes/exposure", response_model=RouteExposure, dependencies=WRITE)
    def routes_exposure(req: RouteExposureRequest) -> RouteExposure:
        for lat, lon in req.waypoints:
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise HTTPException(status_code=422, detail="waypoint out of range")
        return engine().route_exposure(req)

    @app.get("/api/export/kmz", dependencies=READ)
    def export_kmz(
        coverage_track: str | None = Query(
            default=None, description="Track id for a coverage overlay"
        ),
        rx_alt_m: float | None = Query(default=None, ge=0),
        rx_alt_ref: str = Query(default="agl", pattern="^(agl|msl)$"),
        radius_km: float = Query(default=60.0, gt=1.0, le=300.0),
    ) -> Response:
        state_now = EngineState.model_validate(_current_payload(app)["data"])
        grid = None
        label = "Coverage"
        if coverage_track:
            try:
                grid = engine().track_coverage(
                    coverage_track, rx_alt_m=rx_alt_m, rx_alt_ref=rx_alt_ref, radius_km=radius_km
                )
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="track not found") from exc
            if grid is None:
                raise HTTPException(status_code=409, detail="track has no geolocation fix yet")
            label = f"Coverage {coverage_track}"
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(state_now.time))
        filename = f"ew-picture-{stamp}-{state_now.source}.kmz"
        return Response(
            content=build_kmz(state_now, grid, label),
            media_type="application/vnd.google-earth.kmz",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ------------------------------------------------------- recording / replay
    @app.get("/api/recording", response_model=RecordingStatus, dependencies=READ)
    def recording() -> RecordingStatus:
        return recording_status()

    @app.post("/api/recording/start", response_model=RecordingStatus, dependencies=WRITE)
    def recording_start(body: RecordingStart | None = None) -> RecordingStatus:
        require_live()
        if app.state.recorder is not None:
            raise HTTPException(status_code=409, detail="already recording")
        eng = engine()
        name = body.name if body and body.name else default_name(eng.scenario_name)
        path = recording_path(name)
        if path.exists():
            raise HTTPException(status_code=409, detail=f"{path.name} already exists")
        app.state.recorder = Recorder(
            path, scenario=eng.scenario_name, source=eng.source, tick_hz=TICK_HZ
        )
        log.info("recording to %s", path)
        return recording_status()

    @app.post("/api/recording/stop", response_model=RecordingInfo, dependencies=WRITE)
    def recording_stop() -> RecordingInfo:
        rec: Recorder | None = app.state.recorder
        if rec is None:
            raise HTTPException(status_code=409, detail="not recording")
        app.state.recorder = None
        info = rec.close()
        log.info("recording closed: %s (%d frames)", info.name, info.frames)
        return info

    @app.get("/api/recordings", response_model=list[RecordingInfo], dependencies=READ)
    def recordings() -> list[RecordingInfo]:
        return list_recordings(app.state.recordings_dir)

    @app.get("/api/replay", response_model=ReplayStatus | None, dependencies=READ)
    def replay() -> ReplayStatus | None:
        player: Player | None = app.state.player
        return player.status() if player is not None else None

    @app.post("/api/replay/start", response_model=ReplayStatus, dependencies=WRITE)
    def replay_start(body: ReplayStart) -> ReplayStatus:
        if app.state.recorder is not None:
            raise HTTPException(status_code=409, detail="stop recording before replaying")
        if body.speed <= 0:
            raise HTTPException(status_code=422, detail="speed must be positive")
        path = recording_path(body.name)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="recording not found")
        try:
            recording = Recording.load(path)
        except RecordingError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        app.state.player = Player(recording, speed=body.speed)
        log.info("replaying %s (%d frames)", path.name, len(recording.frames))
        return app.state.player.status()

    @app.post("/api/replay/control", response_model=ReplayStatus, dependencies=WRITE)
    def replay_control(body: ReplayControl) -> ReplayStatus:
        player: Player | None = app.state.player
        if player is None:
            raise HTTPException(status_code=409, detail="no replay active")
        if body.speed is not None:
            try:
                player.set_speed(body.speed)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if body.seek_s is not None:
            player.seek(body.seek_s)
        if body.playing is not None:
            player.playing = body.playing
        return player.status()

    @app.post("/api/replay/stop", response_model=EngineState, dependencies=WRITE)
    def replay_stop() -> EngineState:
        if app.state.player is None:
            raise HTTPException(status_code=409, detail="no replay active")
        app.state.player = None
        log.info("replay stopped; live picture resumed")
        return engine().state()

    @app.get("/api/links", response_model=list[LinkStatus], dependencies=READ)
    def links() -> list[LinkStatus]:
        return engine().links

    @app.get("/api/links/{link_id}/relay-grid", response_model=RelayGrid, dependencies=READ)
    def relay_grid(
        link_id: str,
        relay_alt_m: float = Query(default=300.0, ge=0),
        relay_alt_ref: str = Query(default="agl", pattern="^(agl|msl)$"),
        radius_km: float | None = Query(default=None, gt=1.0, le=300.0),
        n: int = Query(default=60, ge=10, le=100),
    ) -> RelayGrid:
        try:
            return engine().relay_grid(
                link_id,
                relay_alt_m=relay_alt_m,
                relay_alt_ref=relay_alt_ref,
                radius_km=radius_km,
                n=n,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="link not found") from exc

    @app.websocket("/ws/stream")
    async def stream(ws: WebSocket) -> None:
        role = websocket_role(app.state.auth, ws)
        if role is None:
            await ws.close(code=4401, reason="authentication required")
            return
        await ws.accept()
        bc: Broadcaster = app.state.broadcaster
        bc.clients.add(ws)
        try:
            await ws.send_json({"type": "hello", "version": __version__, "tick_hz": TICK_HZ})
            await ws.send_json(_current_payload(app))
            while True:
                # Clients may send pings or retune requests.
                msg = await ws.receive_json()
                if (
                    msg.get("type") == "retune"
                    and app.state.player is None
                    and role == Role.OPERATOR
                ):
                    update = ReceiverUpdate.model_validate(msg.get("data", {}))
                    set_receiver(update)
        except WebSocketDisconnect:
            pass
        except Exception as exc:  # noqa: BLE001
            log.warning("websocket closed: %s", exc)
        finally:
            bc.clients.discard(ws)

    return app


app = create_app()
