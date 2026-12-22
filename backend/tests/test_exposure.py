import numpy as np
import pytest

from ew_core import geo
from ew_core.engine import Engine
from ew_core.exposure import route_exposure, sample_route
from ew_core.models import (
    Classification,
    EmitterClass,
    EmitterTrack,
    GeoFix,
    Position,
    RouteExposureRequest,
    ThreatLevel,
    TrackStatus,
)
from ew_core.propagation import PropagationModel
from ew_core.terrain import FlatTerrain


def _track(
    tid,
    lat,
    lon,
    eirp,
    cls=EmitterClass.SURVEILLANCE_RADAR,
    threat=ThreatLevel.MEDIUM,
    geo_fix=True,
):
    return EmitterTrack(
        id=tid,
        status=TrackStatus.CONFIRMED,
        freq_hz=3e9,
        bandwidth_hz=2e6,
        power_dbm=-60,
        bearing_deg=10.0,
        pulse=None,
        classification=Classification(
            library_id="X", name=f"radar {tid}", emitter_class=cls, threat=threat, confidence=0.9
        ),
        hits=50,
        first_seen=0,
        last_seen=10,
        geo=GeoFix(position=Position(lat=lat, lon=lon), error_radius_m=2000, n_bearings=40)
        if geo_fix
        else None,
        est_eirp_dbm=eirp if geo_fix else None,
    )


def test_sample_route_hits_every_waypoint_and_spacing():
    wps = [(55.0, -1.0), (55.0, -0.5), (55.2, -0.5)]
    lats, lons, along = sample_route(wps, 1000.0)
    assert (lats[0], lons[0], along[0]) == (55.0, -1.0, 0.0)
    assert lats[-1] == 55.2 and lons[-1] == -0.5
    leg1 = geo.distance_m(55.0, -1.0, 55.0, -0.5)
    assert any(abs(a - leg1) < 1e-6 for a in along)
    assert np.all(np.diff(along) > 0) and np.max(np.diff(along)) <= 1000.0 + 1e-6
    assert along[-1] == pytest.approx(leg1 + geo.distance_m(55.0, -0.5, 55.2, -0.5), rel=1e-9)


def test_exposure_is_near_the_emitter_and_scored_by_threat():
    prop = PropagationModel(FlatTerrain())
    # Route runs east along 55 N; a radar sits 10 km north of the midpoint.
    wps = [(55.0, -1.5), (55.0, 0.5)]
    strong = _track("E-1", 55.09, -0.5, 70.0, threat=ThreatLevel.HIGH)
    far = _track("E-2", 57.5, -0.5, 60.0, threat=ThreatLevel.LOW)
    nofix = _track("E-3", 55.0, 0.0, 90.0, geo_fix=False)
    comms = _track("E-4", 55.09, -0.5, 70.0, cls=EmitterClass.VOICE_COMMS)
    req = RouteExposureRequest(waypoints=wps, alt_m=300, step_m=1000, speed_kt=120)
    res = route_exposure(req, [strong, far, nofix, comms], prop, default_threshold_dbm=-60.0)
    assert res.scored_tracks == 2 and res.skipped_tracks == ["E-3"]
    by = {e.track_id: e for e in res.emitters}
    assert 0.1 < by["E-1"].exposed_fraction <= 1.0
    assert by["E-2"].exposed_fraction == 0.0 and by["E-2"].segments == []
    assert res.emitters[0].track_id == "E-1"  # highest threat first
    assert res.score == pytest.approx(by["E-1"].exposed_fraction * 3 + 0.0)
    assert res.exposed_fraction == pytest.approx(by["E-1"].exposed_fraction)
    # Exposure is centred on the closest approach and contiguous.
    seg = by["E-1"].segments
    assert len(seg) == 1 and seg[0].start_m < res.length_m / 2 < seg[0].end_m
    mid = min(res.samples, key=lambda s: abs(s.along_m - res.length_m / 2))
    assert "E-1" in mid.exposed_by and mid.max_dbm is not None and mid.max_dbm >= -60
    assert res.samples[0].exposed_by == [] and res.duration_s == pytest.approx(
        res.length_m / (120 * 0.514444)
    )
    # Explicit track selection scores comms too; a higher threshold shrinks exposure.
    res2 = route_exposure(
        RouteExposureRequest(waypoints=wps, step_m=1000, track_ids=["E-4"], threshold_dbm=-50.0),
        [strong, far, nofix, comms],
        prop,
        -60.0,
    )
    assert res2.scored_tracks == 1 and res2.emitters[0].track_id == "E-4"
    assert res2.emitters[0].exposed_fraction < by["E-1"].exposed_fraction


def test_engine_and_api_route_exposure():
    from fastapi.testclient import TestClient

    from ew_core.api import create_app

    eng = Engine("quiet_range", seed=2, start_time=0.0)
    for _ in range(600):
        eng.tick(0.2)
    req = RouteExposureRequest(waypoints=[(55.3, -1.8), (55.5, -1.0)], step_m=2000)
    res = eng.route_exposure(req)
    assert res.threshold_dbm == pytest.approx(
        eng.spectrum.noise_floor_dbm + eng.receiver.detection_threshold_db
    )
    assert res.scored_tracks >= 1 and res.emitters[0].exposed_fraction > 0
    with TestClient(create_app()) as c:
        r = c.post(
            "/api/routes/exposure", json={"waypoints": [[55.3, -1.8], [55.5, -1.0]], "step_m": 5000}
        )
        assert r.status_code == 200 and r.json()["length_m"] > 50_000
        assert c.post("/api/routes/exposure", json={"waypoints": [[55.3, -1.8]]}).status_code == 422
        assert (
            c.post("/api/routes/exposure", json={"waypoints": [[95, 0], [0, 0]]}).status_code == 422
        )
