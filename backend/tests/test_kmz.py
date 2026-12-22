import io
import xml.etree.ElementTree as ET
import zipfile

import numpy as np
import pytest

from ew_core.engine import Engine
from ew_core.kmz import build_kml, build_kmz, coverage_png, rgba_png

NS = {"k": "http://www.opengis.net/kml/2.2"}


def _engine_with_fix():
    eng = Engine("quiet_range", seed=2, start_time=0.0)
    for _ in range(600):
        eng.tick(0.2)
    assert any(t.geo is not None for t in eng.tracks), "no fix to export"
    return eng


def test_png_encoder_is_valid():
    img = np.zeros((3, 5, 4), np.uint8)
    img[..., 3] = 255
    png = rgba_png(img)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and b"IHDR" in png and png.endswith(b"IEND\xaeB`\x82")
    with pytest.raises(ValueError):
        rgba_png(np.zeros((3, 5, 3), np.uint8))


def test_kml_contains_tracks_bearings_blue_and_source_label():
    eng = _engine_with_fix()
    state = eng.state()
    kml = build_kml(state)
    root = ET.fromstring(kml)
    doc = root.find("k:Document", NS)
    assert doc is not None
    desc = doc.findtext("k:description", namespaces=NS) or ""
    assert "SIMULATION" in desc and "not live" in desc
    names = [n.text for n in root.iter("{http://www.opengis.net/kml/2.2}name")]
    assert "Ownship" in names and "Emitter tracks" in names and "Blue network" in names
    fixed = next(t for t in state.tracks if t.geo is not None)
    assert any(n and n.startswith(f"{fixed.id} ") for n in names)
    assert any(n and "error radius" in n for n in names)
    assert any(n and "bearing" in n for n in names)
    assert any(n == "Aircraft data link" for n in names)
    # Every coordinate parses as lon,lat[,alt].
    for c in root.iter("{http://www.opengis.net/kml/2.2}coordinates"):
        for triple in (c.text or "").split():
            lon, lat, *_ = (float(v) for v in triple.split(","))
            assert -180 <= lon <= 180 and -90 <= lat <= 90


def test_kmz_bundles_coverage_overlay():
    eng = _engine_with_fix()
    fixed = next(t for t in eng.tracks if t.geo is not None)
    grid = eng.track_coverage(fixed.id, n=20, radius_km=30)
    assert grid is not None
    data = build_kmz(eng.state(), grid, f"Coverage {fixed.id}")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert set(z.namelist()) == {"doc.kml", "coverage.png"}
        kml = z.read("doc.kml").decode()
        png = z.read("coverage.png")
    assert "<GroundOverlay>" in kml and "coverage.png" in kml
    assert png == coverage_png(grid) and png[:8] == b"\x89PNG\r\n\x1a\n"
    plain = build_kmz(eng.state())
    with zipfile.ZipFile(io.BytesIO(plain)) as z:
        assert z.namelist() == ["doc.kml"]
