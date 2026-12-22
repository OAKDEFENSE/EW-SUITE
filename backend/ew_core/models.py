"""Shared data models for the EW core service and its API."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class ThreatLevel(StrEnum):
    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


THREAT_RANK: dict[ThreatLevel, int] = {
    ThreatLevel.NONE: 0,
    ThreatLevel.LOW: 1,
    ThreatLevel.MEDIUM: 2,
    ThreatLevel.HIGH: 3,
    ThreatLevel.CRITICAL: 4,
}


class EmitterClass(StrEnum):
    SURVEILLANCE_RADAR = "surveillance_radar"
    NAVIGATION_RADAR = "navigation_radar"
    FIRE_CONTROL_RADAR = "fire_control_radar"
    VOICE_COMMS = "voice_comms"
    DATA_LINK = "data_link"
    UAS_CONTROL = "uas_control"
    UAS_VIDEO = "uas_video"
    JAMMER = "jammer"
    UNKNOWN = "unknown"


class PulseParams(BaseModel):
    """Pulse descriptor measurements for a pulsed emitter."""

    pri_us: float = Field(description="Pulse repetition interval, microseconds")
    pw_us: float = Field(description="Pulse width, microseconds")


class SignalLibraryEntry(BaseModel):
    id: str
    name: str
    emitter_class: EmitterClass
    threat: ThreatLevel
    freq_min_hz: float
    freq_max_hz: float
    pulsed: bool
    pri_min_us: float | None = None
    pri_max_us: float | None = None
    pw_min_us: float | None = None
    pw_max_us: float | None = None
    bw_min_hz: float | None = Field(default=None, description="Minimum occupied bandwidth")
    bw_max_hz: float | None = Field(default=None, description="Maximum occupied bandwidth")
    notes: str = ""


class ClockSource(StrEnum):
    """Where a sensor node's timestamps come from. Only ``simulation`` and ``system`` exist
    today; ``gnss`` and ``ptp`` are reserved for fielded nodes with a disciplined clock."""

    SIMULATION = "simulation"
    SYSTEM = "system"
    GNSS = "gnss"
    PTP = "ptp"


class NodeInfo(BaseModel):
    """Identity and clock quality of the sensor node producing detections and tracks."""

    node_id: str = Field(description="Stable identifier of this sensor node")
    clock_source: ClockSource
    clock_uncertainty_s: float | None = Field(
        default=None,
        ge=0.0,
        description="One-sigma timestamp uncertainty in seconds; null when not known",
    )


class Position(BaseModel):
    lat: float
    lon: float
    alt_m: float = 0.0


class Ownship(BaseModel):
    position: Position
    heading_deg: float
    speed_mps: float


class Detection(BaseModel):
    """A signal detected in one spectrum frame, optionally enriched with DF and PDW data."""

    freq_hz: float
    bandwidth_hz: float
    power_dbm: float
    bearing_deg: float | None = None
    bearing_ambiguous: bool = Field(
        default=False,
        description="The DF estimator found another bearing that fits the samples about as "
        "well (linear-array mirror, grating lobe); not used for geolocation",
    )
    pulse: PulseParams | None = None
    toa_s: float | None = Field(
        default=None, description="Arrival time of the latest burst edge in this node's clock"
    )


class DfSetup(BaseModel):
    """How bearings are made: the array the DF channel samples and the estimator run on it."""

    array: str = Field(description="Array geometry, e.g. uca5 (five-element circular)")
    n_elements: int
    method: Literal["music", "bartlett", "interferometer"]
    snapshots: int = Field(description="Samples per element per bearing estimate")
    design_freq_hz: float = Field(description="Frequency the element spacing was set for")


class GeoMethod(StrEnum):
    BEARINGS_ONLY = "bearings_only"
    """One moving platform: bearings accumulated along its track."""
    MULTI_NODE = "multi_node"
    """Simultaneous bearings from two or more sensor nodes at different positions."""
    TDOA = "tdoa"
    """Time difference of arrival between three or more time-synchronised nodes."""


class GeoFix(BaseModel):
    position: Position
    error_radius_m: float
    n_bearings: int
    method: GeoMethod = GeoMethod.BEARINGS_ONLY
    node_ids: list[str] = Field(default_factory=list, description="Nodes whose bearings fixed it")


class NodeBearing(BaseModel):
    """One bearing a remote sensor node reports on a signal it sees."""

    freq_hz: float = Field(gt=0)
    bandwidth_hz: float = Field(default=0.0, ge=0)
    bearing_deg: float = Field(ge=0, lt=360)
    power_dbm: float
    ambiguous: bool = False
    toa_s: float | None = Field(
        default=None, description="Arrival time of the latest burst edge in the node's clock"
    )


class NodeReport(BaseModel):
    """What a remote sensor node sends: where it is, when, and what it bears on."""

    node_id: str = Field(min_length=1)
    time: float
    position: Position
    clock_source: ClockSource = ClockSource.SYSTEM
    clock_uncertainty_s: float | None = Field(default=None, ge=0)
    bearings: list[NodeBearing] = Field(default_factory=list)


class RemoteNodeStatus(BaseModel):
    node_id: str
    position: Position
    last_report: float
    age_s: float
    bearings: list[NodeBearing]
    clock_source: ClockSource
    simulated: bool = Field(description="Generated inside this service, not received")


class Classification(BaseModel):
    library_id: str | None
    name: str
    emitter_class: EmitterClass
    threat: ThreatLevel
    confidence: float = Field(ge=0.0, le=1.0)


UNKNOWN_CLASSIFICATION = Classification(
    library_id=None,
    name="Unknown emitter",
    emitter_class=EmitterClass.UNKNOWN,
    threat=ThreatLevel.LOW,
    confidence=0.0,
)


class TrackStatus(StrEnum):
    TENTATIVE = "tentative"
    CONFIRMED = "confirmed"
    LOST = "lost"


class EmitterTrack(BaseModel):
    id: str
    status: TrackStatus
    freq_hz: float
    bandwidth_hz: float
    power_dbm: float
    bearing_deg: float | None
    pulse: PulseParams | None
    classification: Classification
    hits: int
    first_seen: float
    last_seen: float
    geo: GeoFix | None = None
    peak_power_dbm: float | None = Field(
        default=None, description="Highest received power over the recent window"
    )
    est_eirp_dbm: float | None = Field(
        default=None, description="EIRP estimated from peak power and path loss to the fix"
    )
    los: bool | None = Field(
        default=None, description="Whether the geolocated fix is line-of-sight from ownship"
    )
    ambiguous_bearings: int = Field(
        default=0, description="Bearing measurements rejected as ambiguous by the DF estimator"
    )
    node_ids: list[str] = Field(
        default_factory=list, description="Sensor nodes that contributed detections"
    )


class AlertKind(StrEnum):
    NEW_TRACK = "new_track"
    THREAT = "threat"
    TRACK_LOST = "track_lost"
    GEO_FIX = "geo_fix"
    LINK = "link"
    SYSTEM = "system"


class Alert(BaseModel):
    id: int
    time: float
    severity: ThreatLevel
    kind: AlertKind
    track_id: str | None
    message: str
    node_id: str | None = Field(default=None, description="Node that raised the alert")


class SpectrumFrame(BaseModel):
    time: float
    start_hz: float
    stop_hz: float
    power_dbm: list[float]
    noise_floor_dbm: float

    @property
    def n_bins(self) -> int:
        return len(self.power_dbm)

    @property
    def bin_width_hz(self) -> float:
        return (self.stop_hz - self.start_hz) / max(self.n_bins, 1)


class ReceiverConfig(BaseModel):
    start_hz: float = Field(default=30e6, gt=0)
    stop_hz: float = Field(default=18e9, gt=0)
    n_bins: int = Field(default=2048, ge=64, le=16384)
    detection_threshold_db: float = Field(default=10.0, ge=3.0, le=40.0)

    @property
    def bin_width_hz(self) -> float:
        return (self.stop_hz - self.start_hz) / self.n_bins


class ScenarioInfo(BaseModel):
    name: str
    title: str
    description: str


# ----------------------------------------------------------------- blue force links


class BlueNodeKind(StrEnum):
    OWNSHIP = "ownship"
    GROUND = "ground"
    UAS = "uas"
    RELAY = "relay"
    SHIP = "ship"


class BlueNode(BaseModel):
    id: str
    name: str
    kind: BlueNodeKind
    position: Position | None = Field(
        default=None, description="Fixed position; None only for the ownship node"
    )
    alt_ref: Literal["agl", "msl"] = "agl"
    antenna_gain_dbi: float = 2.0
    noise_figure_db: float = 5.0


class BlueLink(BaseModel):
    id: str
    name: str
    tx: str
    rx: str
    freq_hz: float = Field(gt=0)
    bandwidth_hz: float = Field(gt=0)
    tx_power_dbm: float
    tx_gain_dbi: float = 2.0
    required_snr_db: float = 10.0


class BlueNetwork(BaseModel):
    nodes: list[BlueNode] = Field(default_factory=list)
    links: list[BlueLink] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_refs(self) -> BlueNetwork:
        ids = [n.id for n in self.nodes]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate node ids")
        if sum(1 for n in self.nodes if n.kind == BlueNodeKind.OWNSHIP) > 1:
            raise ValueError("at most one ownship node")
        for n in self.nodes:
            if n.kind != BlueNodeKind.OWNSHIP and n.position is None:
                raise ValueError(f"node {n.id} needs a position")
        link_ids = [link.id for link in self.links]
        if len(link_ids) != len(set(link_ids)):
            raise ValueError("duplicate link ids")
        for link in self.links:
            if link.tx not in ids or link.rx not in ids:
                raise ValueError(f"link {link.id} references an unknown node")
            if link.tx == link.rx:
                raise ValueError(f"link {link.id} has the same node at both ends")
        return self

    def node(self, node_id: str) -> BlueNode | None:
        return next((n for n in self.nodes if n.id == node_id), None)

    def link(self, link_id: str) -> BlueLink | None:
        return next((link for link in self.links if link.id == link_id), None)


class LinkState(StrEnum):
    OK = "ok"
    MARGINAL = "marginal"
    FAILED = "failed"


class LinkInterferer(BaseModel):
    track_id: str
    name: str
    freq_hz: float
    jam_dbm: float = Field(description="In-band interference power at the link receiver")
    los: bool


class LinkStatus(BaseModel):
    link_id: str
    name: str
    tx: str
    rx: str
    tx_position: Position
    rx_position: Position
    distance_m: float
    los: bool
    signal_dbm: float
    noise_dbm: float
    jam_dbm: float | None
    snr_db: float
    sinr_db: float
    margin_db: float
    state: LinkState
    interferers: list[LinkInterferer] = Field(default_factory=list)
    unlocated_interferers: list[str] = Field(
        default_factory=list, description="In-band tracks detected but not yet geolocated"
    )


class RelayGrid(BaseModel):
    """Minimum two-hop link margin (dB) for a relay placed at each cell.

    Rows run north to south, columns west to east.
    """

    link_id: str
    bounds: GridBounds
    n: int
    margin_db: list[list[float]]
    relay_alt_m: float
    relay_alt_ref: Literal["agl", "msl"]
    best: Position | None
    best_margin_db: float | None
    direct_margin_db: float


# ------------------------------------------------------------ provenance / replay

DataSource = Literal["simulation", "live", "replay", "capture"]
"""Where a state frame came from. Every frame the service emits carries one so that the
console can label it: ``simulation`` for the built-in RF environment, ``live`` for a hardware
receiver adapter, ``replay`` for frames read back from a recording, ``capture`` for recorded
I/Q samples processed through the pipeline."""


class CaptureInfo(BaseModel):
    """A recorded multichannel I/Q capture being processed as the receiver source."""

    name: str
    fs: float
    centre_hz: float
    n_channels: int
    duration_s: float
    position_s: float
    looping: bool
    ended: bool
    geometry: str
    calibration_offset_db: float = Field(
        description="Added to dBFS to give the displayed level; 0 means uncalibrated"
    )
    synthetic: bool = Field(description="True when the file was generated, not recorded")


class ReplayStatus(BaseModel):
    name: str = Field(description="Recording file name")
    recorded_source: DataSource
    recorded_at: float = Field(description="Epoch seconds when the recording started")
    scenario: str
    position_s: float
    duration_s: float
    speed: float
    playing: bool
    frame: int
    frames: int


class RecordingStatus(BaseModel):
    recording: bool
    name: str | None = None
    frames: int = 0
    bytes: int = 0
    started: float | None = None


class RecordingInfo(BaseModel):
    name: str
    scenario: str
    source: DataSource
    created: float
    frames: int
    duration_s: float
    bytes: int
    complete: bool = Field(description="False if the recording has no end marker")


class EngineState(BaseModel):
    time: float
    scenario: str
    node: NodeInfo
    receiver: ReceiverConfig
    ownship: Ownship
    spectrum: SpectrumFrame
    tracks: list[EmitterTrack]
    alerts: list[Alert]
    blue: BlueNetwork
    links: list[LinkStatus]
    source: DataSource = "simulation"
    replay: ReplayStatus | None = None
    df: DfSetup | None = Field(default=None, description="DF channel configuration")
    capture: CaptureInfo | None = None
    nodes: list[RemoteNodeStatus] = Field(default_factory=list)


# ------------------------------------------------------------------ radar detectability


class RadarAssumptions(BaseModel):
    """What the ESM picture does not know about a radar's receiver, stated explicitly."""

    rx_gain_dbi: float = Field(default=30.0, description="Radar receive antenna gain")
    noise_figure_db: float = Field(default=5.0, ge=0.0)
    bandwidth_hz: float = Field(
        default=1e6, gt=0.0, description="Receiver bandwidth; 1 / pulse width when known"
    )
    n_pulses: int = Field(default=10, ge=1, description="Pulses integrated per look")
    required_snr_db: float = Field(default=13.0, description="Single-look detection SNR")


class DetectabilityGrid(BaseModel):
    """Echo SNR margin (dB above the required SNR) for a target of ``rcs_m2`` at each cell.

    Rows run north to south, columns west to east. Positive margin means the radar is
    estimated to detect the target there under the stated assumptions.
    """

    track_id: str | None
    bounds: GridBounds
    n: int
    margin_db: list[list[float]]
    detectable_fraction: float
    radar: Position
    eirp_dbm: float
    freq_hz: float
    rcs_m2: float
    target_alt_m: float
    target_alt_ref: Literal["agl", "msl"]
    assumptions: RadarAssumptions


# ---------------------------------------------------------------------- route exposure


class RouteExposureRequest(BaseModel):
    """A planned route to score against the emitters the ESM picture has geolocated."""

    waypoints: list[tuple[float, float]] = Field(min_length=2, description="[lat, lon] pairs")
    alt_m: float = Field(default=300.0, ge=0.0)
    alt_ref: Literal["agl", "msl"] = "agl"
    speed_kt: float = Field(default=120.0, gt=0.0)
    step_m: float = Field(default=500.0, ge=50.0, le=10_000.0, description="Sample spacing")
    threshold_dbm: float | None = Field(
        default=None,
        description="Illumination level counted as exposure; default is the receiver's own "
        "detection threshold above the noise floor",
    )
    track_ids: list[str] | None = Field(
        default=None,
        description="Tracks to score against; default is every geolocated radar track with "
        "an EIRP estimate",
    )
    rcs_m2: float | None = Field(
        default=None,
        gt=0.0,
        description="Target radar cross-section. When set, exposure means the radar is "
        "estimated to detect the target (two-way budget) rather than merely illuminate it",
    )
    radar: RadarAssumptions = Field(default_factory=RadarAssumptions)


class RouteSegment(BaseModel):
    start_m: float
    end_m: float
    peak_dbm: float


class EmitterExposure(BaseModel):
    track_id: str
    name: str
    emitter_class: EmitterClass
    threat: ThreatLevel
    exposed_fraction: float = Field(ge=0.0, le=1.0)
    exposed_m: float
    exposed_s: float
    first_exposed_m: float | None
    peak_dbm: float | None
    segments: list[RouteSegment]


class RouteSample(BaseModel):
    lat: float
    lon: float
    along_m: float
    time_s: float
    max_dbm: float | None = Field(description="Strongest illumination from any scored emitter")
    exposed_by: list[str]


class RouteExposure(BaseModel):
    """Where along a route the platform is exposed to geolocated emitters.

    ``basis="illumination"`` is a one-way proxy: the route lies inside an emitter's
    footprint at the chosen altitude. ``basis="detection"`` adds the target cross-section
    and a two-way budget under stated radar assumptions: the radar is estimated to detect
    the platform there.
    """

    basis: Literal["illumination", "detection"] = "illumination"
    rcs_m2: float | None = None
    radar: RadarAssumptions | None = None
    length_m: float
    duration_s: float
    threshold_dbm: float
    alt_m: float
    alt_ref: Literal["agl", "msl"]
    exposed_fraction: float
    exposed_s: float
    score: float = Field(
        ge=0.0, description="Sum over emitters of exposed fraction weighted by threat rank"
    )
    emitters: list[EmitterExposure]
    samples: list[RouteSample]
    scored_tracks: int
    skipped_tracks: list[str] = Field(description="Requested tracks without a usable fix")


class TerrainInfo(BaseModel):
    model: str
    description: str


class GridBounds(BaseModel):
    south: float
    west: float
    north: float
    east: float


class TerrainGrid(BaseModel):
    """Elevation raster. Rows run north to south, columns west to east."""

    bounds: GridBounds
    n_lat: int
    n_lon: int
    elevation_m: list[list[float]]


class CoverageRequest(BaseModel):
    lat: float
    lon: float
    alt_agl_m: float = Field(default=10.0, ge=0.0, description="Transmit antenna height AGL")
    eirp_dbm: float
    freq_hz: float = Field(gt=0)
    rx_alt_m: float = Field(default=50.0, ge=0.0)
    rx_alt_ref: Literal["agl", "msl"] = "agl"
    radius_km: float = Field(default=60.0, gt=1.0, le=300.0)
    n: int = Field(default=80, ge=10, le=120)
    threshold_dbm: float = Field(default=-90.0, description="Receiver sensitivity for shading")


class CoverageGrid(BaseModel):
    """Received-power raster. Rows run north to south, columns west to east."""

    bounds: GridBounds
    n: int
    power_dbm: list[list[float]]
    threshold_dbm: float
    covered_fraction: float
    tx: Position
    eirp_dbm: float
    freq_hz: float
    rx_alt_m: float
    rx_alt_ref: Literal["agl", "msl"]
