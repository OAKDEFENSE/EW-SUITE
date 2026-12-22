import pytest
from fastapi.testclient import TestClient

from ew_core import geo
from ew_core.api import create_app
from ew_core.engine import Engine
from ew_core.models import (
    Detection,
    GeoMethod,
    NodeBearing,
    NodeReport,
    Ownship,
    Position,
)
from ew_core.tracker import Tracker

EMITTER = (55.60, -1.00)


def _bearing(lat, lon):
    return geo.bearing_deg(lat, lon, EMITTER[0], EMITTER[1])


def _report(node_id, lat, lon, t, freq=2.95e9, ambiguous=False, off_deg=0.0):
    return NodeReport(
        node_id=node_id,
        time=t,
        position=Position(lat=lat, lon=lon, alt_m=10),
        bearings=[
            NodeBearing(
                freq_hz=freq,
                bearing_deg=(_bearing(lat, lon) + off_deg) % 360,
                power_dbm=-60,
                ambiguous=ambiguous,
            )
        ],
    )


def _tracker_with_track():
    tr = Tracker([])
    own = Ownship(position=Position(lat=55.30, lon=-1.30, alt_m=3000), heading_deg=0, speed_mps=100)
    det = Detection(
        freq_hz=2.95e9, bandwidth_hz=2e6, power_dbm=-60, bearing_deg=_bearing(55.30, -1.30)
    )
    for i in range(3):
        tr.update([det], own, float(i), 1e5)
    return tr, own


def test_two_fixed_nodes_fix_an_emitter_the_platform_cannot_yet():
    tr, own = _tracker_with_track()
    track = tr.tracks[0]
    assert track.geo is None
    reports = {
        "node-2": _report("node-2", 55.90, -0.60, 2.5),
        "node-3": _report("node-3", 55.35, -0.40, 2.6),
    }
    events = tr.fuse_remote(reports, own, 3.0)
    track = tr.tracks[0]
    assert track.geo is not None and track.geo.method == GeoMethod.MULTI_NODE
    assert set(track.geo.node_ids) == {"node-1", "node-2", "node-3"}
    assert geo.distance_m(track.geo.position.lat, track.geo.position.lon, *EMITTER) < 3000
    assert track.node_ids == ["node-1", "node-2", "node-3"]
    assert [e.kind.value for e in events] == ["geo_fix"]
    # Second call does not re-alert.
    assert tr.fuse_remote(reports, own, 3.2) == []


def test_fusion_ignores_stale_ambiguous_and_off_frequency_reports():
    tr, own = _tracker_with_track()
    stale = {
        "node-2": _report("node-2", 55.90, -0.60, -20.0),
        "node-3": _report("node-3", 55.35, -0.40, -20.0),
    }
    assert tr.fuse_remote(stale, own, 3.0) == [] and tr.tracks[0].geo is None
    amb = {"node-2": _report("node-2", 55.90, -0.60, 2.5, ambiguous=True)}
    assert tr.fuse_remote(amb, own, 3.0) == [] and tr.tracks[0].geo is None
    wrong = {"node-2": _report("node-2", 55.90, -0.60, 2.5, freq=9.4e9)}
    assert tr.fuse_remote(wrong, own, 3.0) == [] and tr.tracks[0].geo is None


def test_tighter_fix_wins_in_both_directions():
    tr, own = _tracker_with_track()
    one = {"node-2": _report("node-2", 55.90, -0.60, 2.5)}
    tr.fuse_remote(one, own, 3.0)
    first = tr.tracks[0].geo
    assert first is not None and first.n_bearings == 2
    two = {**one, "node-3": _report("node-3", 55.35, -0.40, 2.6)}
    tr.fuse_remote(two, own, 3.5)
    second = tr.tracks[0].geo
    assert second is not None and second.n_bearings == 3
    assert second.error_radius_m <= first.error_radius_m
    # A grossly wrong extra node makes the solve worse; the better fix is kept.
    bad = {**two, "node-4": _report("node-4", 55.70, -1.60, 2.7, off_deg=25.0)}
    tr.fuse_remote(bad, own, 3.8)
    assert tr.tracks[0].geo is not None
    assert (
        tr.tracks[0].geo.error_radius_m <= second.error_radius_m or tr.tracks[0].geo.n_bearings == 3
    )


def test_engine_simulated_nodes_fix_quickly_and_report_status():
    nodes = [
        ("node-2", Position(lat=55.90, lon=-0.60, alt_m=15)),
        ("node-3", Position(lat=55.35, lon=-0.40, alt_m=15)),
    ]
    eng = Engine("quiet_range", seed=3, start_time=0.0, simulated_nodes=nodes)
    for _ in range(40):  # 8 s of scenario time: far too short for a single platform
        eng.tick(0.2)
    st = eng.state()
    assert {n.node_id for n in st.nodes} == {"node-2", "node-3"}
    assert all(n.simulated and n.clock_source == "simulation" and n.bearings for n in st.nodes)
    fixed = [t for t in st.tracks if t.geo is not None]
    assert fixed and all(t.geo.method in (GeoMethod.MULTI_NODE, GeoMethod.TDOA) for t in fixed)
    truth = {e.freq_hz: (e.lat, e.lon) for e in eng.env.scenario.emitters}
    for t in fixed:
        lat, lon = min(truth.items(), key=lambda kv: abs(kv[0] - t.freq_hz))[1]
        assert geo.distance_m(t.geo.position.lat, t.geo.position.lon, lat, lon) < 8000
    assert any(
        "by nodes" in a.message or "TDOA across" in a.message
        for a in st.alerts
        if a.kind == "geo_fix"
    )
    # Reloading keeps the nodes and clears their reports.
    eng.load_scenario("quiet_range")
    assert eng.remote_reports == {} and len(eng.sim_nodes) == 2
    with pytest.raises(ValueError):
        eng.ingest_report(_report("node-1", 55.0, -1.0, 0.0))


def test_api_node_reports(monkeypatch):
    monkeypatch.setenv("EW_REMOTE_NODES", "node-2:55.90,-0.60,15")
    monkeypatch.setenv("EW_SCENARIO", "quiet_range")
    with TestClient(create_app()) as c:
        t = c.get("/api/state").json()["time"]
        body = _report("node-3", 55.35, -0.40, t).model_dump(mode="json")
        r = c.post("/api/nodes/node-3/report", json=body)
        assert r.status_code == 200 and r.json()["simulated"] is False
        assert c.post("/api/nodes/node-9/report", json=body).status_code == 422
        assert (
            c.post("/api/nodes/node-2/report", json={**body, "node_id": "node-2"}).status_code
            == 409
        )
        ids = {n["node_id"] for n in c.get("/api/nodes").json()}
        assert "node-3" in ids
    monkeypatch.setenv("EW_REMOTE_NODES", "garbage")
    with pytest.raises(RuntimeError):
        with TestClient(create_app()):
            pass
