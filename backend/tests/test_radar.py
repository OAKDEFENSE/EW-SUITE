import math

import numpy as np
import pytest

from ew_core.engine import Engine
from ew_core.exposure import route_exposure
from ew_core.models import RadarAssumptions, RouteExposureRequest
from ew_core.propagation import PropagationModel
from ew_core.radar import detectability_grid, echo_snr_db, noise_dbm, rcs_gain_db
from ew_core.terrain import FlatTerrain
from tests.test_exposure import _track


def test_radar_equation_scales_as_textbook():
    prop = PropagationModel(FlatTerrain())
    a = RadarAssumptions()
    lat, lon = 55.0, -1.0
    lons = np.array(
        [
            lon + 10 / 111.2 / math.cos(math.radians(lat)),
            lon + 20 / 111.2 / math.cos(math.radians(lat)),
        ]
    )
    lats = np.array([lat, lat])
    snr = echo_snr_db(prop, lat, lon, 1000.0, 90.0, 3e9, lats, lons, 1000.0, 1.0, a)
    # Fourth-power law: doubling range costs 12 dB in free space.
    assert snr[0] - snr[1] == pytest.approx(12.04, abs=0.1)
    # Ten times the cross-section gains 10 dB; ten pulses integrated gain 10 dB.
    snr10 = echo_snr_db(prop, lat, lon, 1000.0, 90.0, 3e9, lats, lons, 1000.0, 10.0, a)
    assert snr10[0] - snr[0] == pytest.approx(10.0, abs=1e-6)
    a1 = a.model_copy(update={"n_pulses": 1})
    assert snr[0] - echo_snr_db(prop, lat, lon, 1000.0, 90.0, 3e9, lats, lons, 1000.0, 1.0, a1)[
        0
    ] == pytest.approx(10.0)
    assert noise_dbm(1e6, 5.0) == pytest.approx(-109.0)
    assert rcs_gain_db(1.0, 3e9) == pytest.approx(
        10 * math.log10(4 * math.pi / 0.0999308**2), abs=0.01
    )


def test_detectability_grid_grows_with_rcs_and_fits_bounds():
    prop = PropagationModel(FlatTerrain())
    kw = dict(
        lat=55.0,
        lon=-1.0,
        tx_alt_msl=20.0,
        eirp_dbm=90.0,
        freq_hz=3e9,
        target_alt_m=300.0,
        target_alt_ref="agl",
        radius_km=60.0,
        n=40,
        assumptions=RadarAssumptions(),
    )
    small = detectability_grid(prop, rcs_m2=0.01, **kw)
    big = detectability_grid(prop, rcs_m2=10.0, **kw)
    assert small.n == 40 and len(small.margin_db) == 40 and len(small.margin_db[0]) == 40
    assert 0.0 < small.detectable_fraction < big.detectable_fraction <= 1.0
    centre = big.margin_db[20][20]
    assert centre > big.margin_db[0][0]
    assert big.bounds.north > kw["lat"] > big.bounds.south
    assert big.assumptions.n_pulses == 10 and big.rcs_m2 == 10.0


def test_route_exposure_detection_basis():
    prop = PropagationModel(FlatTerrain())
    wps = [(55.0, -1.5), (55.0, 0.5)]
    radar = _track("E-1", 55.09, -0.5, 70.0)
    illum = route_exposure(RouteExposureRequest(waypoints=wps, step_m=1000), [radar], prop, -60.0)
    tiny = route_exposure(
        RouteExposureRequest(waypoints=wps, step_m=1000, rcs_m2=0.001), [radar], prop, -60.0
    )
    large = route_exposure(
        RouteExposureRequest(waypoints=wps, step_m=1000, rcs_m2=100.0), [radar], prop, -60.0
    )
    assert illum.basis == "illumination" and tiny.basis == "detection" and tiny.radar is not None
    assert tiny.rcs_m2 == 0.001 and tiny.threshold_dbm == 0.0
    assert tiny.emitters[0].exposed_fraction < large.emitters[0].exposed_fraction
    # Detection basis reports SNR margin as the sample level, so exposed samples are >= 0.
    assert all(s.max_dbm >= 0 for s in large.samples if s.exposed_by)


def test_engine_and_api_detectability():
    from fastapi.testclient import TestClient

    from ew_core.api import create_app

    eng = Engine("quiet_range", seed=2, start_time=0.0)
    for _ in range(600):
        eng.tick(0.2)
    fixed = next(t for t in eng.tracks if t.geo is not None)
    g = eng.track_detectability(fixed.id, rcs_m2=1.0, n=20, radius_km=40)
    assert g is not None and g.track_id == fixed.id and g.target_alt_ref == "msl"
    if fixed.pulse is not None:
        assert g.assumptions.bandwidth_hz == pytest.approx(1e6 / fixed.pulse.pw_us)
    with pytest.raises(KeyError):
        eng.track_detectability("E-999")
    with TestClient(create_app()) as c:
        assert c.get("/api/tracks/E-999/detectability").status_code == 404
        r = c.get("/api/tracks/E-001/detectability", params={"rcs_m2": 0})
        assert r.status_code == 422
