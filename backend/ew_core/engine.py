"""Ties the receiver front end, detector, tracker and alerting together."""

from __future__ import annotations

import math
import time
from collections import deque

import numpy as np

from .capture import CaptureReceiver
from .detector import detect, fuse_descriptors
from .eventlog import EventLog
from .exposure import route_exposure
from .library import DEFAULT_LIBRARY
from .links import LinkBudget
from .models import (
    Alert,
    AlertKind,
    BlueNetwork,
    ClockSource,
    CoverageGrid,
    CoverageRequest,
    DetectabilityGrid,
    EmitterTrack,
    EngineState,
    GeoMethod,
    GridBounds,
    LinkState,
    LinkStatus,
    NodeInfo,
    NodeReport,
    Position,
    RadarAssumptions,
    ReceiverConfig,
    RelayGrid,
    RemoteNodeStatus,
    RouteExposure,
    RouteExposureRequest,
    ScenarioInfo,
    SignalLibraryEntry,
    SpectrumFrame,
    TerrainGrid,
    TerrainInfo,
    ThreatLevel,
)
from .propagation import PropagationModel
from .radar import detectability_grid
from .scenarios import ScenarioDoc, scenario_from_doc
from .simulation import RfEnvironment, Scenario, SimulatedNode, build_scenarios
from .terrain import Terrain, load_terrain
from .tracker import ASSUMED_EMITTER_AGL_M, Tracker, TrackEvent, TrackEventKind


def _fmt_freq(hz: float) -> str:
    if hz >= 1e9:
        return f"{hz / 1e9:.3f} GHz"
    if hz >= 1e6:
        return f"{hz / 1e6:.2f} MHz"
    return f"{hz / 1e3:.0f} kHz"


class Engine:
    def __init__(
        self,
        scenario: str = "littoral_patrol",
        *,
        library: list[SignalLibraryEntry] | None = None,
        seed: int | None = None,
        start_time: float | None = None,
        terrain: Terrain | str | None = None,
        node_id: str = "node-1",
        event_log: str | None = None,
        capture: CaptureReceiver | None = None,
        simulated_nodes: list[tuple[str, Position]] | None = None,
    ) -> None:
        self.library = library or DEFAULT_LIBRARY
        # The simulated receiver runs on a simulation clock; a real front end would report
        # its own clock source (system, GNSS or PTP) and uncertainty here.
        self.node = NodeInfo(node_id=node_id, clock_source=ClockSource.SIMULATION)
        self.event_log: EventLog | None = EventLog(event_log, self.node) if event_log else None
        self.receiver = ReceiverConfig()
        self._imported: dict[str, ScenarioDoc] = {}
        self.scenarios = build_scenarios()
        self.terrain: Terrain = (
            terrain if not isinstance(terrain, str | None) else load_terrain(terrain)
        )
        self.propagation = PropagationModel(self.terrain)
        self.tracker = Tracker(self.library, propagation=self.propagation, node_id=node_id)
        self.link_budget = LinkBudget(self.propagation)
        self.links: list[LinkStatus] = []
        self._link_states: dict[str, LinkState] = {}
        self.alerts: deque[Alert] = deque(maxlen=200)
        self._alert_seq = 0
        self._seed = seed
        self.time = start_time if start_time is not None else time.time()
        self.scenario_name = scenario
        self.capture = capture
        if capture is not None:
            # Recorded samples processed live: the receiver is the capture, tuned to its band.
            self.source = "capture"
            self.env = capture  # type: ignore[assignment]
            lo, hi = capture.band
            self.receiver = ReceiverConfig(start_hz=lo, stop_hz=hi, n_bins=1024)
        else:
            self.source = "simulation"
            self.env = RfEnvironment(self.scenarios[scenario], seed=seed, terrain=self.terrain)
        self.blue: BlueNetwork = self.env.scenario.blue_network.model_copy(deep=True)
        self.remote_reports: dict[str, NodeReport] = {}
        self._simulated_ids: set[str] = set()
        self._sim_node_spec = list(simulated_nodes or [])
        self.sim_nodes: list[SimulatedNode] = []
        self._build_sim_nodes()
        self.spectrum: SpectrumFrame = SpectrumFrame(
            time=self.time,
            start_hz=self.receiver.start_hz,
            stop_hz=self.receiver.stop_hz,
            power_dbm=[],
            noise_floor_dbm=-100.0,
        )
        self._push_alert(
            ThreatLevel.NONE,
            AlertKind.SYSTEM,
            None,
            f"Scenario loaded: {self.env.scenario.title}",
        )

    def _build_sim_nodes(self) -> None:
        if self.capture is not None or not self._sim_node_spec:
            self.sim_nodes = []
            return
        self.sim_nodes = [
            SimulatedNode(
                self.env.scenario,
                node_id,
                pos,
                seed=None if self._seed is None else self._seed + 101 + i,
                terrain=self.terrain,
                df_setup=self.env.df_setup,
            )
            for i, (node_id, pos) in enumerate(self._sim_node_spec)
        ]
        self._simulated_ids = {n.node_id for n in self.sim_nodes}

    # ------------------------------------------------------------ remote nodes
    def ingest_report(self, report: NodeReport) -> RemoteNodeStatus:
        """Store the latest report from a sensor node; fusion runs on the next tick."""
        if report.node_id == self.node.node_id:
            raise ValueError("a node cannot report to itself")
        self.remote_reports[report.node_id] = report
        return self._node_status(report)

    def _node_status(self, r: NodeReport) -> RemoteNodeStatus:
        return RemoteNodeStatus(
            node_id=r.node_id,
            position=r.position,
            last_report=r.time,
            age_s=max(0.0, self.time - r.time),
            bearings=r.bearings,
            clock_source=r.clock_source,
            simulated=r.node_id in self._simulated_ids,
        )

    def node_statuses(self, max_age_s: float = 120.0) -> list[RemoteNodeStatus]:
        out = [self._node_status(r) for r in self.remote_reports.values()]
        return [n for n in out if n.age_s <= max_age_s]

    # ------------------------------------------------------------ control
    def list_scenarios(self) -> list[ScenarioInfo]:
        return [s.info() for s in self.scenarios.values()]

    def _catalogue(self) -> dict[str, Scenario]:
        """Fresh scenario objects: built-ins from Python, imports from their documents."""
        cat = build_scenarios()
        for name, doc in self._imported.items():
            cat[name] = scenario_from_doc(doc)
        return cat

    def add_scenario(self, doc: ScenarioDoc) -> ScenarioInfo:
        """Add or replace a scenario in the catalogue without loading it."""
        self._imported[doc.name] = doc
        self.scenarios = self._catalogue()
        return self.scenarios[doc.name].info()

    def load_scenario(self, name: str) -> None:
        if name not in self.scenarios:
            raise KeyError(name)
        if self.capture is not None:
            raise RuntimeError("a capture is the receiver source; scenarios cannot be loaded")
        # Rebuild so a reloaded scenario starts from its initial geometry.
        self.scenarios = self._catalogue()
        self.scenario_name = name
        self.env = RfEnvironment(self.scenarios[name], seed=self._seed, terrain=self.terrain)
        self.blue = self.env.scenario.blue_network.model_copy(deep=True)
        self.links = []
        self._link_states = {}
        self.remote_reports = {}
        self._build_sim_nodes()
        self.tracker.reset()
        self._push_alert(
            ThreatLevel.NONE,
            AlertKind.SYSTEM,
            None,
            f"Scenario loaded: {self.env.scenario.title}",
        )

    def set_receiver(self, cfg: ReceiverConfig) -> ReceiverConfig:
        if cfg.stop_hz <= cfg.start_hz:
            raise ValueError("stop_hz must be greater than start_hz")
        if self.capture is not None:
            lo, hi = self.capture.band
            if cfg.start_hz != lo or cfg.stop_hz != hi:
                raise ValueError("the capture fixes the band; only n_bins and threshold can change")
        self.receiver = cfg
        self._push_alert(
            ThreatLevel.NONE,
            AlertKind.SYSTEM,
            None,
            f"Receiver tuned {_fmt_freq(cfg.start_hz)} - {_fmt_freq(cfg.stop_hz)}",
        )
        return self.receiver

    def set_library(self, entries: list[SignalLibraryEntry]) -> list[SignalLibraryEntry]:
        """Swap the signal library; existing tracks reclassify on their next update."""
        self.library = list(entries)
        self.tracker.library = self.library
        self._push_alert(
            ThreatLevel.NONE,
            AlertKind.SYSTEM,
            None,
            f"Signal library loaded: {len(self.library)} entries",
        )
        return self.library

    def set_blue(self, network: BlueNetwork) -> BlueNetwork:
        self.blue = network
        self._link_states = {}
        self._push_alert(
            ThreatLevel.NONE,
            AlertKind.SYSTEM,
            None,
            f"Blue network updated: {len(network.nodes)} nodes, {len(network.links)} links",
        )
        return self.blue

    def relay_grid(
        self,
        link_id: str,
        *,
        relay_alt_m: float = 300.0,
        relay_alt_ref: str = "agl",
        radius_km: float | None = None,
        n: int = 60,
    ) -> RelayGrid:
        link = self.blue.link(link_id)
        if link is None:
            raise KeyError(link_id)
        return self.link_budget.relay_grid(
            self.blue,
            link,
            self.env.ownship(),
            self.tracker.tracks,
            relay_alt_m=relay_alt_m,
            relay_alt_ref=relay_alt_ref,
            radius_km=radius_km,
            n=n,
        )

    # --------------------------------------------------------------- tick
    def tick(self, dt: float) -> list[Alert]:
        self.time += dt
        self.env.step(dt)
        ownship = self.env.ownship()
        if self.capture is not None:
            frame, descriptors = self.capture.acquire(self.receiver, self.time, dt)
        else:
            frame, descriptors = self.env.acquire(self.receiver, self.time)
        self.spectrum = frame
        dets = detect(frame, self.receiver.detection_threshold_db)
        dets = fuse_descriptors(dets, descriptors, frame.bin_width_hz)
        events = self.tracker.update(dets, ownship, self.time, frame.bin_width_hz)
        for node in self.sim_nodes:
            self.remote_reports[node.node_id] = node.report(self.receiver, self.time, self.env.t)
        if self.remote_reports:
            events.extend(self.tracker.fuse_remote(self.remote_reports, ownship, self.time))
        alerts = [a for a in (self._alert_for(ev) for ev in events) if a is not None]
        self.links = self.link_budget.evaluate(self.blue, ownship, self.tracker.tracks)
        alerts.extend(self._link_alerts())
        return alerts

    def _link_alerts(self) -> list[Alert]:
        out: list[Alert] = []
        for ls in self.links:
            prev = self._link_states.get(ls.link_id)
            self._link_states[ls.link_id] = ls.state
            if prev is None or prev == ls.state:
                continue
            if ls.state == LinkState.FAILED:
                cause = (
                    "jammed by " + ", ".join(i.track_id for i in ls.interferers)
                    if ls.interferers and ls.jam_dbm is not None and ls.jam_dbm > ls.noise_dbm
                    else "insufficient signal"
                )
                out.append(
                    self._push_alert(
                        ThreatLevel.HIGH,
                        AlertKind.LINK,
                        ls.interferers[0].track_id if ls.interferers else None,
                        f"LINK FAILED: {ls.name} ({cause}, margin {ls.margin_db:+.0f} dB)",
                    )
                )
            elif ls.state == LinkState.MARGINAL:
                out.append(
                    self._push_alert(
                        ThreatLevel.MEDIUM,
                        AlertKind.LINK,
                        ls.interferers[0].track_id if ls.interferers else None,
                        f"Link marginal: {ls.name} (margin {ls.margin_db:+.0f} dB)",
                    )
                )
            elif prev != LinkState.OK:
                out.append(
                    self._push_alert(
                        ThreatLevel.NONE,
                        AlertKind.LINK,
                        None,
                        f"Link restored: {ls.name} (margin {ls.margin_db:+.0f} dB)",
                    )
                )
        return out

    # ------------------------------------------------------- terrain / coverage
    def terrain_info(self) -> TerrainInfo:
        return TerrainInfo(model=self.terrain.name, description=self.terrain.description)

    def terrain_grid(self, bounds: GridBounds, n: int = 120) -> TerrainGrid:
        if bounds.north <= bounds.south or bounds.east <= bounds.west:
            raise ValueError("bounds must have north > south and east > west")
        aspect = (
            (bounds.east - bounds.west)
            * math.cos(math.radians((bounds.north + bounds.south) / 2))
            / (bounds.north - bounds.south)
        )
        n_lat = n
        n_lon = int(np.clip(round(n * aspect), 10, 2 * n))
        lats = np.linspace(bounds.north, bounds.south, n_lat)  # north -> south
        lons = np.linspace(bounds.west, bounds.east, n_lon)
        grid_lat, grid_lon = np.meshgrid(lats, lons, indexing="ij")
        elev = self.terrain.elevation(grid_lat, grid_lon)
        return TerrainGrid(
            bounds=bounds,
            n_lat=n_lat,
            n_lon=n_lon,
            elevation_m=np.round(elev, 0).tolist(),
        )

    def coverage(self, req: CoverageRequest) -> CoverageGrid:
        dlat = req.radius_km / 111.2
        dlon = req.radius_km / (111.2 * math.cos(math.radians(req.lat)))
        bounds = GridBounds(
            south=req.lat - dlat, west=req.lon - dlon, north=req.lat + dlat, east=req.lon + dlon
        )
        lats = np.linspace(bounds.north, bounds.south, req.n)
        lons = np.linspace(bounds.west, bounds.east, req.n)
        grid_lat, grid_lon = np.meshgrid(lats, lons, indexing="ij")
        flat_lat, flat_lon = grid_lat.ravel(), grid_lon.ravel()
        if req.rx_alt_ref == "agl":
            rx_alt = self.terrain.elevation(flat_lat, flat_lon) + req.rx_alt_m
        else:
            rx_alt = np.full(flat_lat.shape, req.rx_alt_m)
        power = self.propagation.received_power_grid(
            req.lat,
            req.lon,
            self.propagation.msl(req.lat, req.lon, req.alt_agl_m),
            req.eirp_dbm,
            req.freq_hz,
            flat_lat,
            flat_lon,
            rx_alt,
        ).reshape(req.n, req.n)
        return CoverageGrid(
            bounds=bounds,
            n=req.n,
            power_dbm=np.round(power, 1).tolist(),
            threshold_dbm=req.threshold_dbm,
            covered_fraction=float((power >= req.threshold_dbm).mean()),
            tx=Position(lat=req.lat, lon=req.lon, alt_m=req.alt_agl_m),
            eirp_dbm=req.eirp_dbm,
            freq_hz=req.freq_hz,
            rx_alt_m=req.rx_alt_m,
            rx_alt_ref=req.rx_alt_ref,
        )

    def track_coverage(
        self,
        track_id: str,
        *,
        rx_alt_m: float | None = None,
        rx_alt_ref: str = "agl",
        radius_km: float = 60.0,
        n: int = 80,
    ) -> CoverageGrid | None:
        """Coverage of a geolocated track using its estimated EIRP. ``None`` without a fix."""
        t = self.tracker.get(track_id)
        if t is None:
            raise KeyError(track_id)
        if t.geo is None or t.est_eirp_dbm is None:
            return None
        if rx_alt_m is None:
            rx_alt_m, rx_alt_ref = self.env.ownship().position.alt_m, "msl"
        threshold = self.spectrum.noise_floor_dbm + self.receiver.detection_threshold_db
        req = CoverageRequest(
            lat=t.geo.position.lat,
            lon=t.geo.position.lon,
            alt_agl_m=ASSUMED_EMITTER_AGL_M,
            eirp_dbm=t.est_eirp_dbm,
            freq_hz=t.freq_hz,
            rx_alt_m=rx_alt_m,
            rx_alt_ref=rx_alt_ref,  # type: ignore[arg-type]
            radius_km=radius_km,
            n=n,
            threshold_dbm=threshold,
        )
        return self.coverage(req)

    def track_detectability(
        self,
        track_id: str,
        *,
        rcs_m2: float = 1.0,
        target_alt_m: float | None = None,
        target_alt_ref: str = "agl",
        radius_km: float = 60.0,
        n: int = 80,
        assumptions: RadarAssumptions | None = None,
    ) -> DetectabilityGrid | None:
        """Where a geolocated radar track is estimated to detect a target of ``rcs_m2``.
        ``None`` without a fix. The receiver bandwidth defaults to 1 / pulse width."""
        t = self.tracker.get(track_id)
        if t is None:
            raise KeyError(track_id)
        if t.geo is None or t.est_eirp_dbm is None:
            return None
        a = assumptions or RadarAssumptions()
        if assumptions is None and t.pulse is not None and t.pulse.pw_us > 0:
            a = a.model_copy(update={"bandwidth_hz": 1e6 / t.pulse.pw_us})
        if target_alt_m is None:
            target_alt_m, target_alt_ref = self.env.ownship().position.alt_m, "msl"
        return detectability_grid(
            self.propagation,
            lat=t.geo.position.lat,
            lon=t.geo.position.lon,
            tx_alt_msl=self.propagation.msl(
                t.geo.position.lat, t.geo.position.lon, ASSUMED_EMITTER_AGL_M
            ),
            eirp_dbm=t.est_eirp_dbm,
            freq_hz=t.freq_hz,
            rcs_m2=rcs_m2,
            target_alt_m=target_alt_m,
            target_alt_ref=target_alt_ref,
            radius_km=radius_km,
            n=n,
            assumptions=a,
            track_id=t.id,
        )

    def route_exposure(self, req: RouteExposureRequest) -> RouteExposure:
        """Score a planned route against the geolocated emitters in the current picture."""
        threshold = self.spectrum.noise_floor_dbm + self.receiver.detection_threshold_db
        return route_exposure(req, self.tracker.tracks, self.propagation, threshold)

    # -------------------------------------------------------------- state
    @property
    def tracks(self) -> list[EmitterTrack]:
        return self.tracker.tracks

    def state(self) -> EngineState:
        return EngineState(
            time=self.time,
            scenario=self.scenario_name,
            node=self.node,
            receiver=self.receiver,
            ownship=self.env.ownship(),
            spectrum=self.spectrum,
            tracks=self.tracker.tracks,
            alerts=list(self.alerts),
            blue=self.blue,
            links=self.links,
            source=self.source,
            df=self.env.df_setup,
            capture=self.capture.info() if self.capture is not None else None,
            nodes=self.node_statuses(),
        )

    # ------------------------------------------------------------- alerts
    def _push_alert(
        self, severity: ThreatLevel, kind: AlertKind, track_id: str | None, message: str
    ) -> Alert:
        self._alert_seq += 1
        alert = Alert(
            id=self._alert_seq,
            time=self.time,
            severity=severity,
            kind=kind,
            track_id=track_id,
            message=message,
            node_id=self.node.node_id,
        )
        self.alerts.append(alert)
        if self.event_log is not None:
            track = self.tracker.get(track_id) if track_id is not None else None
            self.event_log.alert(alert, track)
        return alert

    def close(self) -> None:
        if self.event_log is not None:
            self.event_log.close()

    def _alert_for(self, ev: TrackEvent) -> Alert | None:
        t = ev.track
        label = f"{t.id} {t.classification.name} @ {_fmt_freq(t.freq_hz)}"
        brg = f", brg {t.bearing_deg:03.0f}" if t.bearing_deg is not None else ""
        if ev.kind == TrackEventKind.CONFIRMED:
            return self._push_alert(
                t.classification.threat, AlertKind.NEW_TRACK, t.id, f"New emitter {label}{brg}"
            )
        if ev.kind == TrackEventKind.THREAT:
            return self._push_alert(
                t.classification.threat,
                AlertKind.THREAT,
                t.id,
                f"THREAT {t.classification.threat.upper()}: {label}{brg}",
            )
        if ev.kind == TrackEventKind.LOST:
            return self._push_alert(ThreatLevel.NONE, AlertKind.TRACK_LOST, t.id, f"Lost {label}")
        if ev.kind == TrackEventKind.GEO_FIX and t.geo is not None:
            how = (
                f" by {'TDOA across' if t.geo.method == GeoMethod.TDOA else 'nodes'} "
                f"{', '.join(t.geo.node_ids)}"
                if t.geo.method != GeoMethod.BEARINGS_ONLY
                else ""
            )
            return self._push_alert(
                t.classification.threat,
                AlertKind.GEO_FIX,
                t.id,
                f"Geolocated {label}: {t.geo.position.lat:.3f}, {t.geo.position.lon:.3f} "
                f"(±{t.geo.error_radius_m / 1000:.1f} km){how}",
            )
        return None
