"""Simulated RF environment.

The simulation plays the role of an ESM receiver front end. Each tick it produces:

* a wideband power spectrum (``SpectrumFrame``) covering the receiver's tuned band, and
* a list of ``PulseDescriptor`` records: per-signal DF bearing and pulse measurements, the
  way a real ESM receiver emits pulse descriptor words (PDWs) alongside raw spectrum.

Replace :class:`RfEnvironment` with a hardware adapter that returns the same two things
and the rest of the pipeline (detector, tracker, classifier, API) is unchanged.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from . import df as dfmod
from . import geo
from .models import (
    BlueLink,
    BlueNetwork,
    BlueNode,
    BlueNodeKind,
    ClockSource,
    DfSetup,
    EmitterClass,
    NodeBearing,
    NodeReport,
    Ownship,
    Position,
    PulseParams,
    ReceiverConfig,
    ScenarioInfo,
    SpectrumFrame,
)
from .propagation import PropagationModel
from .terrain import FlatTerrain, Terrain

MHZ = 1e6
GHZ = 1e9
KT = 0.514444  # knots -> m/s


@dataclass
class SimEmitter:
    id: str
    name: str
    lat: float
    lon: float
    freq_hz: float
    bandwidth_hz: float
    eirp_dbm: float
    pulsed: bool = False
    pri_us: float = 0.0
    pw_us: float = 0.0
    scan_period_s: float = 0.0  # 0 = no scan (steady illumination)
    beamwidth_deg: float = 2.0
    sidelobe_db: float = -25.0
    duty_cycle: float = 1.0  # fraction of burst_period_s spent transmitting
    burst_period_s: float = 10.0
    speed_mps: float = 0.0
    heading_deg: float = 0.0
    alt_m: float = 10.0  # antenna height above ground level
    start_time_s: float = 0.0  # silent until this scenario time
    truth_class: EmitterClass | None = None  # what a correct classification would report

    def step(self, dt: float) -> None:
        if self.speed_mps > 0:
            self.lat, self.lon = geo.destination(
                self.lat, self.lon, self.heading_deg, self.speed_mps * dt
            )

    def transmitting(self, t: float) -> bool:
        if t < self.start_time_s:
            return False
        if self.duty_cycle >= 1.0:
            return True
        return (t % self.burst_period_s) < self.duty_cycle * self.burst_period_s

    def antenna_gain_db(self, t: float, bearing_to_rx_deg: float) -> float:
        """Relative gain toward the receiver for a rotating antenna."""
        if self.scan_period_s <= 0:
            return 0.0
        pointing = (t / self.scan_period_s) * 360.0 % 360.0
        off = geo.angular_diff_deg(pointing, bearing_to_rx_deg)
        half = self.beamwidth_deg / 2
        if off <= half:
            return 0.0
        if off <= 3 * half:
            # Taper from main lobe into first sidelobe.
            return self.sidelobe_db * (off - half) / (2 * half)
        return self.sidelobe_db


@dataclass
class Route:
    waypoints: list[tuple[float, float]]
    speed_mps: float
    alt_m: float
    _leg: int = 0
    _progress_m: float = 0.0

    def position_heading(self) -> tuple[float, float, float]:
        a = self.waypoints[self._leg]
        b = self.waypoints[(self._leg + 1) % len(self.waypoints)]
        brg = geo.bearing_deg(a[0], a[1], b[0], b[1])
        lat, lon = geo.destination(a[0], a[1], brg, self._progress_m)
        return lat, lon, brg

    def step(self, dt: float) -> None:
        self._progress_m += self.speed_mps * dt
        while True:
            a = self.waypoints[self._leg]
            b = self.waypoints[(self._leg + 1) % len(self.waypoints)]
            leg_len = geo.distance_m(a[0], a[1], b[0], b[1])
            if self._progress_m < leg_len:
                return
            self._progress_m -= leg_len
            self._leg = (self._leg + 1) % len(self.waypoints)


@dataclass
class Scenario:
    name: str
    title: str
    description: str
    route: Route
    emitters: list[SimEmitter] = field(default_factory=list)
    noise_floor_dbm: float = -100.0
    blue_network: BlueNetwork = field(default_factory=BlueNetwork)

    def info(self) -> ScenarioInfo:
        return ScenarioInfo(name=self.name, title=self.title, description=self.description)


@dataclass
class PulseDescriptor:
    """Per-signal measurement a DF/PDW channel would report alongside the spectrum."""

    freq_hz: float
    bearing_deg: float
    power_dbm: float
    pulse: PulseParams | None
    bearing_ambiguous: bool = False
    toa_s: float | None = None


SIM_CLOCK_SIGMA_S = 30e-9
"""Timing error applied to every simulated time of arrival (a GNSS-disciplined clock plus a
burst-edge measurement). Stated so TDOA fixes are weighted by a declared uncertainty."""


DEFAULT_DF_SETUP = DfSetup(
    array="uca5", n_elements=5, method="music", snapshots=32, design_freq_hz=3e9
)
"""Five-element circular array with a half-wavelength chord at 3 GHz, MUSIC on 32 snapshots.
The chord is a quarter wavelength at 1.5 GHz and 1.5 wavelengths at 9 GHz; the estimator
flags any bearing that a second spectrum peak explains about as well."""


def littoral_blue_network() -> BlueNetwork:
    """Own forces for the littoral scenario: a coastal ground station flying a UAS, with a
    tethered relay available, plus the patrol aircraft's own data link."""
    return BlueNetwork(
        nodes=[
            BlueNode(
                id="OWN",
                name="Patrol aircraft",
                kind=BlueNodeKind.OWNSHIP,
                antenna_gain_dbi=3.0,
            ),
            BlueNode(
                id="GCS",
                name="Coastal ground control station",
                kind=BlueNodeKind.GROUND,
                position=Position(lat=55.42, lon=-1.58, alt_m=15.0),
                antenna_gain_dbi=8.0,
                noise_figure_db=4.0,
            ),
            BlueNode(
                id="HAWK1",
                name="Hawk-1 (blue UAS)",
                kind=BlueNodeKind.UAS,
                position=Position(lat=55.62, lon=-1.05, alt_m=600.0),
                alt_ref="msl",
                antenna_gain_dbi=2.0,
            ),
            BlueNode(
                id="RELAY1",
                name="Relay-1 (tethered)",
                kind=BlueNodeKind.RELAY,
                position=Position(lat=55.50, lon=-1.40, alt_m=300.0),
                antenna_gain_dbi=4.0,
            ),
        ],
        links=[
            BlueLink(
                id="C2-UP",
                name="Hawk-1 C2 uplink",
                tx="GCS",
                rx="HAWK1",
                freq_hz=1.35 * GHZ,
                bandwidth_hz=5 * MHZ,
                tx_power_dbm=40.0,
                tx_gain_dbi=8.0,
                required_snr_db=10.0,
            ),
            BlueLink(
                id="TLM-DN",
                name="Hawk-1 telemetry",
                tx="HAWK1",
                rx="GCS",
                freq_hz=1.36 * GHZ,
                bandwidth_hz=2 * MHZ,
                tx_power_dbm=33.0,
                tx_gain_dbi=2.0,
                required_snr_db=8.0,
            ),
            BlueLink(
                id="VID-DN",
                name="Hawk-1 video",
                tx="HAWK1",
                rx="GCS",
                freq_hz=5.76 * GHZ,
                bandwidth_hz=10 * MHZ,
                tx_power_dbm=40.0,
                tx_gain_dbi=5.0,
                required_snr_db=8.0,
            ),
            BlueLink(
                id="RLY-UP",
                name="C2 via Relay-1 (GCS leg)",
                tx="GCS",
                rx="RELAY1",
                freq_hz=1.35 * GHZ,
                bandwidth_hz=5 * MHZ,
                tx_power_dbm=40.0,
                tx_gain_dbi=8.0,
                required_snr_db=10.0,
            ),
            BlueLink(
                id="RLY-DN",
                name="C2 via Relay-1 (UAS leg)",
                tx="RELAY1",
                rx="HAWK1",
                freq_hz=1.35 * GHZ,
                bandwidth_hz=5 * MHZ,
                tx_power_dbm=37.0,
                tx_gain_dbi=4.0,
                required_snr_db=10.0,
            ),
            BlueLink(
                id="ADL",
                name="Aircraft data link",
                tx="OWN",
                rx="GCS",
                freq_hz=1.05 * GHZ,
                bandwidth_hz=3 * MHZ,
                tx_power_dbm=47.0,
                tx_gain_dbi=3.0,
                required_snr_db=10.0,
            ),
        ],
    )


def quiet_blue_network() -> BlueNetwork:
    return BlueNetwork(
        nodes=[
            BlueNode(id="OWN", name="Patrol aircraft", kind=BlueNodeKind.OWNSHIP),
            BlueNode(
                id="GCS",
                name="Range control",
                kind=BlueNodeKind.GROUND,
                position=Position(lat=55.42, lon=-1.58, alt_m=15.0),
                antenna_gain_dbi=8.0,
            ),
        ],
        links=[
            BlueLink(
                id="ADL",
                name="Aircraft data link",
                tx="OWN",
                rx="GCS",
                freq_hz=1.05 * GHZ,
                bandwidth_hz=3 * MHZ,
                tx_power_dbm=47.0,
                tx_gain_dbi=3.0,
            ),
        ],
    )


def build_scenarios() -> dict[str, Scenario]:
    """Scenario catalogue. Geometry is set in the North Sea off north-east England."""
    littoral = Scenario(
        name="littoral_patrol",
        title="Littoral patrol",
        description=(
            "Maritime patrol aircraft flying a racetrack off the coast. Mixed coastal, "
            "shipborne and small-UAS emitters including a fire control radar lock."
        ),
        route=Route(
            waypoints=[(55.40, -0.50), (55.90, -0.20), (56.00, -1.00), (55.50, -1.30)],
            speed_mps=240 * KT,
            alt_m=3000,
        ),
        blue_network=littoral_blue_network(),
        emitters=[
            SimEmitter(
                id="SIM-ASR",
                truth_class=EmitterClass.SURVEILLANCE_RADAR,
                name="Coastal air surveillance radar",
                lat=55.35,
                lon=-1.55,
                freq_hz=2.905 * GHZ,
                bandwidth_hz=2 * MHZ,
                eirp_dbm=95,
                pulsed=True,
                pri_us=1000,
                pw_us=10,
                scan_period_s=10,
                beamwidth_deg=2,
                sidelobe_db=-25,
            ),
            SimEmitter(
                id="SIM-NAV",
                truth_class=EmitterClass.NAVIGATION_RADAR,
                name="Merchant vessel navigation radar",
                lat=55.75,
                lon=-0.40,
                freq_hz=9.41 * GHZ,
                bandwidth_hz=12 * MHZ,
                eirp_dbm=78,
                pulsed=True,
                pri_us=600,
                pw_us=0.3,
                scan_period_s=2.5,
                beamwidth_deg=1.5,
                sidelobe_db=-22,
                speed_mps=7,
                heading_deg=200,
            ),
            SimEmitter(
                id="SIM-FCR",
                truth_class=EmitterClass.FIRE_CONTROL_RADAR,
                name="Patrol craft fire control radar",
                lat=55.95,
                lon=-0.10,
                freq_hz=9.02 * GHZ,
                bandwidth_hz=5 * MHZ,
                eirp_dbm=86,
                pulsed=True,
                pri_us=250,
                pw_us=0.5,
                scan_period_s=0,
                speed_mps=12,
                heading_deg=250,
            ),
            SimEmitter(
                id="SIM-DL",
                truth_class=EmitterClass.DATA_LINK,
                name="Patrol craft data link terminal",
                lat=55.95,
                lon=-0.10,
                freq_hz=1.10 * GHZ,
                bandwidth_hz=3 * MHZ,
                eirp_dbm=70,
                pulsed=True,
                pri_us=13,
                pw_us=6.4,
                speed_mps=12,
                heading_deg=250,
            ),
            SimEmitter(
                id="SIM-VHF",
                truth_class=EmitterClass.VOICE_COMMS,
                name="VHF tactical voice net",
                lat=55.30,
                lon=-1.60,
                freq_hz=46.5 * MHZ,
                bandwidth_hz=25e3,
                eirp_dbm=42,
                duty_cycle=0.4,
                burst_period_s=12,
            ),
            SimEmitter(
                id="SIM-JAM",
                truth_class=EmitterClass.JAMMER,
                name="Trawler barrage jammer",
                lat=55.55,
                lon=-1.30,
                freq_hz=1.355 * GHZ,
                bandwidth_hz=40 * MHZ,
                eirp_dbm=66,
                speed_mps=4,
                heading_deg=180,
                alt_m=12,
                start_time_s=45.0,
            ),
            SimEmitter(
                id="SIM-VHF-INLAND",
                truth_class=EmitterClass.VOICE_COMMS,
                name="Inland VHF repeater",
                lat=55.42,
                lon=-2.35,
                freq_hz=68.2 * MHZ,
                bandwidth_hz=25e3,
                eirp_dbm=47,
                alt_m=25,
            ),
            SimEmitter(
                id="SIM-MAR",
                truth_class=EmitterClass.VOICE_COMMS,
                name="Merchant vessel marine VHF",
                lat=55.75,
                lon=-0.40,
                freq_hz=156.8 * MHZ,
                bandwidth_hz=25e3,
                eirp_dbm=44,
                duty_cycle=0.15,
                burst_period_s=30,
                speed_mps=7,
                heading_deg=200,
            ),
            SimEmitter(
                id="SIM-UAS-C2",
                truth_class=EmitterClass.UAS_CONTROL,
                name="Small UAS command link",
                lat=55.80,
                lon=-0.90,
                freq_hz=2.44 * GHZ,
                bandwidth_hz=20 * MHZ,
                eirp_dbm=38,
                speed_mps=20,
                heading_deg=90,
                alt_m=120,
            ),
            SimEmitter(
                id="SIM-UAS-VID",
                truth_class=EmitterClass.UAS_VIDEO,
                name="Small UAS video downlink",
                lat=55.80,
                lon=-0.90,
                freq_hz=5.80 * GHZ,
                bandwidth_hz=20 * MHZ,
                eirp_dbm=36,
                speed_mps=20,
                heading_deg=90,
                alt_m=120,
            ),
        ],
    )

    quiet = Scenario(
        name="quiet_range",
        title="Quiet range",
        description="Training scenario: two benign emitters and a slow ship transit.",
        route=Route(
            waypoints=[(55.60, -0.60), (55.80, -0.60), (55.80, -1.00), (55.60, -1.00)],
            speed_mps=180 * KT,
            alt_m=2500,
        ),
        blue_network=quiet_blue_network(),
        emitters=[
            SimEmitter(
                id="SIM-ASR",
                truth_class=EmitterClass.SURVEILLANCE_RADAR,
                name="Coastal air surveillance radar",
                lat=55.35,
                lon=-1.55,
                freq_hz=2.95 * GHZ,
                bandwidth_hz=2 * MHZ,
                eirp_dbm=95,
                pulsed=True,
                pri_us=1100,
                pw_us=8,
                scan_period_s=12,
            ),
            SimEmitter(
                id="SIM-NAV",
                truth_class=EmitterClass.NAVIGATION_RADAR,
                name="Fishing vessel navigation radar",
                lat=55.70,
                lon=-0.80,
                freq_hz=9.44 * GHZ,
                bandwidth_hz=10 * MHZ,
                eirp_dbm=72,
                pulsed=True,
                pri_us=800,
                pw_us=0.25,
                scan_period_s=3,
                speed_mps=4,
                heading_deg=20,
            ),
        ],
    )
    return {littoral.name: littoral, quiet.name: quiet}


class RfEnvironment:
    """Propagates the scenario and synthesises receiver output each tick.

    Bearings are not copied from the geometry. For every signal the DF channel can see,
    the environment synthesises the multichannel samples a real array would receive at
    that bearing and SNR and runs :mod:`ew_core.df` on them, exactly as a hardware adapter
    would on real samples. ``df_setup=None`` falls back to truth plus Gaussian noise of
    ``bearing_sigma_deg`` for tests that need a known error distribution.
    """

    def __init__(
        self,
        scenario: Scenario,
        seed: int | None = None,
        terrain: Terrain | None = None,
        df_setup: DfSetup | None = DEFAULT_DF_SETUP,
    ) -> None:
        self.scenario = scenario
        self.rng = np.random.default_rng(seed)
        self.t = 0.0
        self.bearing_sigma_deg = 2.0
        self.terrain: Terrain = terrain or FlatTerrain()
        self.propagation = PropagationModel(self.terrain)
        self.df_setup = df_setup
        self.df_geom: dfmod.ArrayGeometry | None = (
            dfmod.parse_geometry(
                f"{df_setup.array.rstrip('0123456789')}:{df_setup.n_elements}:half",
                df_setup.design_freq_hz,
            )
            if df_setup is not None
            else None
        )
        # Per-element noise power the DF channel sees, relative to the spectrum noise floor
        # (a DF channel integrates over the signal bandwidth, not the whole band).
        self.df_noise_dbm = scenario.noise_floor_dbm - 6.0

    # ------------------------------------------------------------------ state
    def step(self, dt: float) -> None:
        self.t += dt
        self.scenario.route.step(dt)
        for e in self.scenario.emitters:
            e.step(dt)

    def ownship(self) -> Ownship:
        lat, lon, hdg = self.scenario.route.position_heading()
        return Ownship(
            position=Position(lat=lat, lon=lon, alt_m=self.scenario.route.alt_m),
            heading_deg=hdg,
            speed_mps=self.scenario.route.speed_mps,
        )

    # --------------------------------------------------------------- receiver
    def acquire(
        self, rx: ReceiverConfig, wall_time: float
    ) -> tuple[SpectrumFrame, list[PulseDescriptor]]:
        own = self.ownship()
        n = rx.n_bins
        bin_w = rx.bin_width_hz
        freqs = rx.start_hz + (np.arange(n) + 0.5) * bin_w

        noise_db = self.rng.normal(self.scenario.noise_floor_dbm, 1.5, n)
        power_lin = 10 ** (noise_db / 10)
        descriptors: list[PulseDescriptor] = []
        pending: list[tuple[SimEmitter, float, float, PulseParams | None, float]] = []

        for e in self.scenario.emitters:
            if not e.transmitting(self.t):
                continue
            loss = self.propagation.path_loss(
                e.lat,
                e.lon,
                self.propagation.msl(e.lat, e.lon, e.alt_m),
                own.position.lat,
                own.position.lon,
                own.position.alt_m,
                e.freq_hz,
            )
            brg_to_rx = geo.bearing_deg(e.lat, e.lon, own.position.lat, own.position.lon)
            rx_dbm = (
                e.eirp_dbm
                - loss.total_db
                + e.antenna_gain_db(self.t, brg_to_rx)
                + self.rng.normal(0, 0.8)
            )

            if rx.start_hz <= e.freq_hz <= rx.stop_hz:
                sigma_hz = max(e.bandwidth_hz / 2.355, bin_w * 0.6)
                lo = int(max(0, (e.freq_hz - 3 * sigma_hz - rx.start_hz) // bin_w))
                hi = int(min(n, (e.freq_hz + 3 * sigma_hz - rx.start_hz) // bin_w + 2))
                if hi > lo:
                    seg = freqs[lo:hi]
                    lobe = np.exp(-0.5 * ((seg - e.freq_hz) / sigma_hz) ** 2)
                    power_lin[lo:hi] += 10 ** (rx_dbm / 10) * lobe

            # The DF / PDW channel only reports signals it can actually see.
            if rx_dbm > self.scenario.noise_floor_dbm + 6:
                true_brg = geo.bearing_deg(own.position.lat, own.position.lon, e.lat, e.lon)
                pulse = None
                if e.pulsed:
                    pulse = PulseParams(
                        pri_us=e.pri_us * (1 + self.rng.normal(0, 0.01)),
                        pw_us=e.pw_us * (1 + self.rng.normal(0, 0.03)),
                    )
                slant = math.hypot(
                    geo.distance_m(own.position.lat, own.position.lon, e.lat, e.lon),
                    own.position.alt_m - self.propagation.msl(e.lat, e.lon, e.alt_m),
                )
                toa = wall_time + slant / dfmod.C0 + self.rng.normal(0.0, SIM_CLOCK_SIGMA_S)
                pending.append((e, true_brg, rx_dbm, pulse, toa))

        descriptors = self._direction_find(pending)
        power_db = 10 * np.log10(power_lin)
        frame = SpectrumFrame(
            time=wall_time,
            start_hz=rx.start_hz,
            stop_hz=rx.stop_hz,
            power_dbm=[round(float(v), 1) for v in power_db],
            noise_floor_dbm=float(np.median(power_db)),
        )
        return frame, descriptors

    def _direction_find(
        self, pending: list[tuple[SimEmitter, float, float, PulseParams | None, float]]
    ) -> list[PulseDescriptor]:
        """Bearings for the visible signals: estimated from synthesised array samples when a
        DF setup is configured, otherwise truth plus Gaussian noise."""
        out: list[PulseDescriptor] = []
        if not pending:
            return out
        if self.df_geom is None or self.df_setup is None:
            for e, brg, rx_dbm, pulse, toa in pending:
                noisy = geo.wrap_deg(brg + self.rng.normal(0, self.bearing_sigma_deg))
                out.append(PulseDescriptor(e.freq_hz, noisy, rx_dbm, pulse, toa_s=toa))
            return out
        for e, brg, rx_dbm, pulse, toa in pending:
            snr_db = rx_dbm - self.df_noise_dbm
            x = dfmod.synth_snapshots(
                self.df_geom, e.freq_hz, brg, snr_db, self.df_setup.snapshots, self.rng
            )
            peaks = dfmod.estimate_aoa(x, self.df_geom, e.freq_hz, self.df_setup.method)
            if not peaks or not math.isfinite(peaks[0].az_deg):
                continue
            out.append(
                PulseDescriptor(
                    e.freq_hz,
                    peaks[0].az_deg,
                    rx_dbm,
                    pulse,
                    bearing_ambiguous=peaks[0].ambiguous,
                    toa_s=toa,
                )
            )
        return out


class SimulatedNode(RfEnvironment):
    """A second, fixed sensor node watching the same scenario.

    Shares the scenario object with the main environment and never steps it, so both nodes
    see the same emitter positions. Its bearings come from the same array-sample synthesis
    and estimator as the main receiver, and it reports them as a :class:`NodeReport`, the
    same message a real remote node would send.
    """

    def __init__(
        self,
        scenario: Scenario,
        node_id: str,
        position: Position,
        *,
        seed: int | None = None,
        terrain: Terrain | None = None,
        df_setup: DfSetup | None = DEFAULT_DF_SETUP,
    ) -> None:
        super().__init__(scenario, seed=seed, terrain=terrain, df_setup=df_setup)
        self.node_id = node_id
        self.position = position

    def step(self, dt: float) -> None:  # the main environment moves the scenario
        self.t += dt

    def ownship(self) -> Ownship:
        return Ownship(position=self.position, heading_deg=0.0, speed_mps=0.0)

    def report(self, rx: ReceiverConfig, wall_time: float, scenario_t: float) -> NodeReport:
        self.t = scenario_t
        _, descriptors = self.acquire(rx, wall_time)
        return NodeReport(
            node_id=self.node_id,
            time=wall_time,
            position=self.position,
            clock_source=ClockSource.SIMULATION,
            clock_uncertainty_s=SIM_CLOCK_SIGMA_S,
            bearings=[
                NodeBearing(
                    freq_hz=d.freq_hz,
                    bearing_deg=d.bearing_deg,
                    power_dbm=d.power_dbm,
                    ambiguous=d.bearing_ambiguous,
                    toa_s=d.toa_s,
                )
                for d in descriptors
            ],
        )
