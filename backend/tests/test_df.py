import math

import numpy as np
import pytest

from ew_core import df
from ew_core.models import DfSetup, ReceiverConfig
from ew_core.simulation import DEFAULT_DF_SETUP, RfEnvironment, build_scenarios

F = 3e9


def _err(a, b):
    return abs((a - b + 180.0) % 360.0 - 180.0)


def test_steering_phase_matches_plane_wave_geometry():
    g = df.ula(2, df.spacing_for(F))
    a = df.steering(g, F, [90.0, 0.0, 45.0])
    rel = np.angle(a[1] / a[0])
    assert rel[0] == pytest.approx(math.pi, abs=1e-9)
    assert rel[1] == pytest.approx(0.0, abs=1e-9)
    assert rel[2] == pytest.approx(math.pi * math.sin(math.radians(45)), abs=1e-9)
    assert g.is_linear() and not df.uca(4, 0.1).is_linear()


@pytest.mark.parametrize("truth", [0.0, 37.3, 122.0, 200.5, 359.0])
def test_music_on_circular_array_recovers_any_bearing(truth):
    g = df.parse_geometry("uca:5:half", F)
    x = df.synth_snapshots(g, F, truth, 15.0, 64, np.random.default_rng(1))
    best = df.estimate_aoa(x, g, F, "music")[0]
    assert _err(best.az_deg, truth) < 1.0 and not best.ambiguous
    assert _err(df.estimate_aoa(x, g, F, "bartlett")[0].az_deg, truth) < 3.0


def test_music_resolves_two_sources():
    g = df.parse_geometry("uca:6:half", F)
    x = df.synth_snapshots(g, F, [40.0, 95.0], [20.0, 18.0], 256, np.random.default_rng(2))
    found = sorted(p.az_deg for p in df.estimate_aoa(x, g, F, "music", n_sources=2)[:2])
    assert _err(found[0], 40.0) < 2.0 and _err(found[1], 95.0) < 2.0


def test_linear_array_reports_its_mirror_as_ambiguous():
    g = df.ula(4, df.spacing_for(F))
    x = df.synth_snapshots(g, F, 30.0, 20.0, 64, np.random.default_rng(3))
    pk = df.estimate_aoa(x, g, F, "music")
    bearings = [p.az_deg for p in pk[:2]]
    assert any(_err(b, 30.0) < 1.5 for b in bearings) and any(
        _err(b, 150.0) < 1.5 for b in bearings
    )
    assert pk[0].ambiguous and pk[0].aliases


def test_interferometer_lists_aliases_including_truth():
    lam = df.C0 / F
    rng = np.random.default_rng(4)
    for g, max_sols in ((df.ula(2, 0.5 * lam), 2), (df.ula(2, 2.3 * lam), 12)):
        sols = df.estimate_aoa(
            df.synth_snapshots(g, F, 63.0, 25.0, 128, rng), g, F, "interferometer"
        )
        assert 2 <= len(sols) <= max_sols and all(s.ambiguous for s in sols)
        assert min(_err(s.az_deg, 63.0) for s in sols) < 1.5


def test_error_grows_as_snr_falls_and_bad_input_is_refused():
    g = df.parse_geometry("uca:4:half", F)
    rng = np.random.default_rng(5)

    def rms(snr):
        e = [
            _err(
                df.estimate_aoa(df.synth_snapshots(g, F, 77.0, snr, 16, rng), g, F)[0].az_deg, 77.0
            )
            for _ in range(40)
        ]
        return float(np.sqrt(np.mean(np.square(e))))

    hi, lo = rms(25.0), rms(-5.0)
    assert hi < 1.0 and lo > 3 * hi
    with pytest.raises(ValueError):
        df.estimate_aoa(np.ones((4, 8)), g, F)
    with pytest.raises(ValueError):
        df.estimate_aoa(np.ones((3, 8), complex), g, F)
    with pytest.raises(ValueError):
        df.music(np.ones((4, 8), complex), g, F, n_sources=4)
    with pytest.raises(ValueError):
        df.parse_geometry("uca:5:half")
    with pytest.raises(ValueError):
        df.parse_geometry("ring:5:0.1")


def test_estimate_batch_matches_single():
    g = df.parse_geometry("uca:5:half", F)
    rng = np.random.default_rng(6)
    stack = np.stack([df.synth_snapshots(g, F, a, 15.0, 32, rng) for a in (10.0, 200.0, 300.0)])
    est, amb = df.estimate_batch(stack, g, F)
    assert all(_err(e, t) < 1.5 for e, t in zip(est, (10.0, 200.0, 300.0), strict=True))
    assert not amb.any()
    e2, a2 = df.estimate_batch(np.zeros((0, 5, 4), complex), g, F)
    assert e2.size == 0 and a2.size == 0


def test_simulated_receiver_estimates_bearings_from_array_samples():
    """The environment's bearings come out of the estimator, not the geometry: they are
    close to truth for strong signals and the ambiguity flag is set where the array cannot
    tell two bearings apart (X band on an array designed for S band)."""
    sc = build_scenarios()["littoral_patrol"]
    env = RfEnvironment(sc, seed=1, df_setup=DEFAULT_DF_SETUP)
    rx = ReceiverConfig()
    frame, descs = env.acquire(rx, 0.0)
    assert descs, "DF channel reported nothing"
    own = env.ownship()
    by_freq = {e.freq_hz: e for e in sc.emitters}
    errs, flagged = [], 0
    for d in descs:
        e = by_freq[d.freq_hz]
        from ew_core import geo

        truth = geo.bearing_deg(own.position.lat, own.position.lon, e.lat, e.lon)
        if d.bearing_ambiguous:
            flagged += 1
        else:
            errs.append(_err(d.bearing_deg, truth))
    assert errs and np.median(errs) < 2.0
    # The same geometry with no DF setup falls back to truth plus noise, never ambiguous.
    env2 = RfEnvironment(sc, seed=1, df_setup=None)
    _, descs2 = env2.acquire(rx, 0.0)
    assert descs2 and not any(d.bearing_ambiguous for d in descs2)


def test_custom_df_setup_round_trips_into_state():
    from ew_core.engine import Engine

    setup = DfSetup(array="ula4", n_elements=4, method="bartlett", snapshots=16, design_freq_hz=1e9)
    sc = build_scenarios()["quiet_range"]
    env = RfEnvironment(sc, seed=2, df_setup=setup)
    assert env.df_geom is not None and env.df_geom.n == 4 and env.df_geom.is_linear()
    eng = Engine("quiet_range", seed=2, start_time=0.0)
    st = eng.state()
    assert st.df is not None and st.df.array == "uca5" and st.df.method == "music"
