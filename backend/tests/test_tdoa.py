import numpy as np

from ew_core import geo
from ew_core.engine import Engine
from ew_core.models import (
    ClockSource,
    Detection,
    GeoMethod,
    NodeBearing,
    NodeReport,
    Ownship,
    Position,
)
from ew_core.tracker import Tracker

C0 = geo.C0
EMITTER = (55.60, -1.00)
NODES = [(55.30, -1.30), (55.90, -0.60), (55.35, -0.40), (55.85, -1.45)]


def _toa(lat, lon, t0=1000.0):
    return t0 + geo.distance_m(lat, lon, *EMITTER) / C0


def test_tdoa_fix_recovers_position_and_honest_radius():
    rng = np.random.default_rng(1)
    exact = [(lat, lon, _toa(lat, lon), 30e-9) for lat, lon in NODES]
    lat, lon, err = geo.tdoa_fix(exact)
    assert geo.distance_m(lat, lon, *EMITTER) < 5.0
    assert err < 200.0
    hits = 0
    for _ in range(40):
        noisy = [(a, b, t + rng.normal(0, 30e-9), 30e-9) for a, b, t, _ in exact]
        res = geo.tdoa_fix(noisy)
        assert res is not None
        la, lo, e = res
        d = geo.distance_m(la, lo, *EMITTER)
        assert d < 2000.0
        hits += d <= 2 * e
    assert hits >= 28  # the radius is a real one-sigma-ish figure, not decoration
    # Three nodes suffice; two do not; a bearing-fix start lands in the same place.
    assert geo.tdoa_fix(exact[:3]) is not None
    assert geo.tdoa_fix(exact[:2]) is None
    la, lo, _ = geo.tdoa_fix(exact, init=(55.5, -1.1))
    assert geo.distance_m(la, lo, *EMITTER) < 5.0


def test_tdoa_fix_rejects_degenerate_geometry():
    line = [(55.30 + 0.1 * i, -1.00, _toa(55.30 + 0.1 * i, -1.00), 30e-9) for i in range(4)]
    res = geo.tdoa_fix(line)
    # Collinear nodes cannot resolve the mirror side: either no answer or a huge radius.
    assert res is None or res[2] > 5000.0


def _report(node_id, lat, lon, t, clock=ClockSource.GNSS, unc=30e-9, with_toa=True):
    return NodeReport(
        node_id=node_id,
        time=t,
        position=Position(lat=lat, lon=lon, alt_m=10),
        clock_source=clock,
        clock_uncertainty_s=unc,
        bearings=[
            NodeBearing(
                freq_hz=2.95e9,
                bearing_deg=geo.bearing_deg(lat, lon, *EMITTER),
                power_dbm=-60,
                toa_s=_toa(lat, lon, t) if with_toa else None,
            )
        ],
    )


def test_fusion_prefers_tdoa_when_it_is_tighter():
    tr = Tracker([])
    lat0, lon0 = NODES[0]
    own = Ownship(position=Position(lat=lat0, lon=lon0, alt_m=3000), heading_deg=0, speed_mps=100)
    now = 3.0
    det = Detection(
        freq_hz=2.95e9,
        bandwidth_hz=2e6,
        power_dbm=-60,
        bearing_deg=geo.bearing_deg(lat0, lon0, *EMITTER),
        toa_s=_toa(lat0, lon0, now),
    )
    for i in range(3):
        tr.update([det], own, now - 0.4 + 0.2 * i, 1e5)
    reports = {
        "node-2": _report("node-2", *NODES[1], now),
        "node-3": _report("node-3", *NODES[2], now),
    }
    tr.fuse_remote(reports, own, now)
    g = tr.tracks[0].geo
    assert g is not None and g.method == GeoMethod.TDOA
    assert set(g.node_ids) == {"node-1", "node-2", "node-3"} and g.n_bearings == 3
    assert geo.distance_m(g.position.lat, g.position.lon, *EMITTER) < 500.0
    # Nodes on free-running clocks, or without a time of arrival, fall back to bearings.
    tr2 = Tracker([])
    for i in range(3):
        tr2.update([det], own, now - 0.4 + 0.2 * i, 1e5)
    weak = {
        "node-2": _report("node-2", *NODES[1], now, clock=ClockSource.SYSTEM, unc=None),
        "node-3": _report("node-3", *NODES[2], now, with_toa=False),
    }
    tr2.fuse_remote(weak, own, now)
    g2 = tr2.tracks[0].geo
    assert g2 is not None and g2.method == GeoMethod.MULTI_NODE
    assert g2.error_radius_m > g.error_radius_m


def test_engine_simulated_nodes_reach_tdoa():
    nodes = [
        ("node-2", Position(lat=55.90, lon=-0.60, alt_m=15)),
        ("node-3", Position(lat=55.35, lon=-0.40, alt_m=15)),
    ]
    eng = Engine("quiet_range", seed=4, start_time=0.0, simulated_nodes=nodes)
    for _ in range(30):
        eng.tick(0.2)
    fixed = [t for t in eng.tracks if t.geo is not None]
    assert fixed
    methods = {t.geo.method for t in fixed}
    assert GeoMethod.TDOA in methods
    truth = {e.freq_hz: (e.lat, e.lon) for e in eng.env.scenario.emitters}
    for t in fixed:
        if t.geo.method != GeoMethod.TDOA:
            continue
        lat, lon = min(truth.items(), key=lambda kv: abs(kv[0] - t.freq_hz))[1]
        assert geo.distance_m(t.geo.position.lat, t.geo.position.lon, lat, lon) < 1500.0
        assert t.geo.error_radius_m < 1500.0
    assert any("TDOA across" in a.message for a in eng.alerts)
    st = eng.state()
    assert all(n.clock_source == "simulation" for n in st.nodes)
    assert all(b.toa_s is not None for n in st.nodes for b in n.bearings)
