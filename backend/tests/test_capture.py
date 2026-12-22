import numpy as np
import pytest
from fastapi.testclient import TestClient

from ew_core.api import create_app
from ew_core.capture import CaptureError, CaptureReceiver, load_capture, main, make_demo
from ew_core.engine import Engine
from ew_core.models import Position, ReceiverConfig

FS, F0 = 2e6, 2.44e9


def _err(a, b):
    return abs((a - b + 180.0) % 360.0 - 180.0)


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    return make_demo(
        tmp_path_factory.mktemp("cap") / "synthetic-demo.npy", fs=FS, centre_hz=F0, seconds=1.0
    )


def test_loader_refuses_bad_files(tmp_path, demo):
    x = load_capture(demo)
    assert x.shape[0] == 5 and x.dtype == np.complex128
    np.save(tmp_path / "one.npy", np.zeros(100, np.complex64))
    with pytest.raises(CaptureError, match="2-D"):
        load_capture(tmp_path / "one.npy")
    np.save(tmp_path / "real.npy", np.zeros((5, 100), np.float32))
    with pytest.raises(CaptureError, match="complex"):
        load_capture(tmp_path / "real.npy")
    np.save(tmp_path / "chlast.npy", np.zeros((100, 5), np.complex64))
    assert load_capture(tmp_path / "chlast.npy").shape == (5, 100)
    with pytest.raises(CaptureError):
        load_capture(tmp_path / "missing.npy")
    with pytest.raises(CaptureError, match="elements"):
        CaptureReceiver(demo, fs=FS, centre_hz=F0, geometry="uca:4:half")


def test_acquire_finds_tones_and_their_bearings(demo):
    rx = CaptureReceiver(demo, fs=FS, centre_hz=F0, synthetic=True)
    cfg = ReceiverConfig(start_hz=rx.band[0], stop_hz=rx.band[1], n_bins=1024)
    frame, descs = rx.acquire(cfg, 0.0, 0.2)
    assert frame.n_bins == 1024 and frame.start_hz == F0 - FS / 2
    by_offset = {round((d.freq_hz - F0) / 1e3): d for d in descs}
    assert any(abs(k + 300) < 5 for k in by_offset) and any(abs(k - 450) < 5 for k in by_offset)
    d1 = next(d for k, d in by_offset.items() if abs(k + 300) < 5)
    d2 = next(d for k, d in by_offset.items() if abs(k - 450) < 5)
    assert _err(d1.bearing_deg, 70.0) < 3.0 and _err(d2.bearing_deg, 215.0) < 3.0
    assert d1.pulse is None
    info = rx.info()
    assert info.n_channels == 5 and info.synthetic and info.position_s > 0 and not info.ended


def test_block_wraps_or_ends(demo):
    rx = CaptureReceiver(demo, fs=FS, centre_hz=F0, loop=False)
    cfg = ReceiverConfig(start_hz=rx.band[0], stop_hz=rx.band[1], n_bins=1024)
    frames = 0
    while True:
        frame, _ = rx.acquire(cfg, 0.0, 0.2)
        if not frame.power_dbm:
            break
        frames += 1
        assert frames < 100
    assert rx.ended and rx.info().ended
    looping = CaptureReceiver(demo, fs=FS, centre_hz=F0, loop=True)
    for _ in range(12):
        frame, _ = looping.acquire(cfg, 0.0, 0.2)
        assert frame.power_dbm
    assert not looping.ended


def test_engine_runs_on_capture_and_labels_it(demo):
    cap = CaptureReceiver(
        demo, fs=FS, centre_hz=F0, position=Position(lat=55.5, lon=-1.0, alt_m=20), synthetic=True
    )
    eng = Engine("quiet_range", capture=cap, start_time=0.0)
    assert eng.source == "capture" and eng.receiver.start_hz == F0 - FS / 2
    for _ in range(6):
        eng.tick(0.2)
    st = eng.state()
    assert st.source == "capture" and st.capture is not None and st.capture.synthetic
    assert st.df is not None and st.df.n_elements == 5
    confirmed = [t for t in st.tracks if t.status == "confirmed"]
    assert len(confirmed) >= 2
    assert all(t.bearing_deg is not None for t in confirmed)
    with pytest.raises(RuntimeError):
        eng.load_scenario("littoral_patrol")
    with pytest.raises(ValueError):
        eng.set_receiver(ReceiverConfig(start_hz=1e9, stop_hz=2e9))
    eng.set_receiver(ReceiverConfig(start_hz=F0 - FS / 2, stop_hz=F0 + FS / 2, n_bins=512))
    assert eng.receiver.n_bins == 512


def test_api_capture_source(demo, monkeypatch):
    monkeypatch.setenv("EW_CAPTURE", str(demo))
    monkeypatch.setenv("EW_CAPTURE_FS", str(FS))
    monkeypatch.setenv("EW_CAPTURE_CENTRE_HZ", str(F0))
    monkeypatch.setenv("EW_CAPTURE_POSITION", "55.5,-1.0,20,90")
    monkeypatch.setenv("EW_CAPTURE_SYNTHETIC", "1")
    with TestClient(create_app()) as c:
        body = c.get("/api/state").json()
        assert body["source"] == "capture" and body["capture"]["name"] == demo.name
        assert body["ownship"]["heading_deg"] == 90.0
        assert c.post("/api/scenarios/littoral_patrol/load").status_code == 409
        assert c.put("/api/receiver", json={"start_hz": 1e9}).status_code == 422
    monkeypatch.setenv("EW_CAPTURE_FS", "0")
    with pytest.raises(RuntimeError, match="EW_CAPTURE"):
        with TestClient(create_app()):
            pass


def test_demo_cli(tmp_path, capsys):
    assert main([str(tmp_path / "synthetic.npy"), "--seconds", "0.2"]) == 0
    assert "SYNTHETIC" in capsys.readouterr().err
    assert load_capture(tmp_path / "synthetic.npy").shape[1] == int(2e6 * 0.2)
