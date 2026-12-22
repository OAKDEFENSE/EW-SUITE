"""KMZ export of the tactical picture for Google Earth, ATAK and other KML viewers.

One KMZ holds a KML document with folders for ownship, emitter tracks (fix placemark, error
circle and the current line of bearing), the blue network and, optionally, a coverage raster
as a ground overlay. The raster is written as a PNG with the standard library only. All
positions are WGS-84; altitudes are clamped to ground except the ownship point.

Every document carries the data source (simulation, live or replay) in its description so
the file says what it is wherever it ends up.
"""

from __future__ import annotations

import io
import struct
import zipfile
import zlib
from datetime import UTC, datetime
from xml.sax.saxutils import escape

import numpy as np

from . import geo
from .models import (
    BlueNetwork,
    CoverageGrid,
    EmitterTrack,
    EngineState,
    LinkStatus,
    Position,
    ThreatLevel,
)

THREAT_ABGR = {
    ThreatLevel.NONE: "ff9a9a9a",
    ThreatLevel.LOW: "ff7fd37f",
    ThreatLevel.MEDIUM: "ff33c6ff",
    ThreatLevel.HIGH: "ff4964f0",
    ThreatLevel.CRITICAL: "ff2b2bff",
}
LINK_ABGR = {"ok": "ff7fd37f", "marginal": "ff33c6ff", "failed": "ff4964f0"}
BEARING_LENGTH_M = 150_000.0


# ------------------------------------------------------------------------------- PNG
def _png_chunk(kind: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def rgba_png(rgba: np.ndarray) -> bytes:
    """Encode an (h, w, 4) uint8 array as a PNG using only zlib."""
    if rgba.ndim != 3 or rgba.shape[2] != 4 or rgba.dtype != np.uint8:
        raise ValueError("expected an (h, w, 4) uint8 array")
    h, w = rgba.shape[:2]
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, 9))
        + _png_chunk(b"IEND", b"")
    )


def coverage_png(grid: CoverageGrid) -> bytes:
    """Coverage raster shaded from the detection threshold upward; cells below it are
    transparent, so the overlay only draws where the emitter can be heard."""
    p = np.asarray(grid.power_dbm, float)
    lo, hi = grid.threshold_dbm, grid.threshold_dbm + 40.0
    t = np.clip((p - lo) / (hi - lo), 0.0, 1.0)
    rgba = np.zeros(p.shape + (4,), np.uint8)
    rgba[..., 0] = (255 * t).astype(np.uint8)
    rgba[..., 1] = (200 * (1 - t) + 40 * t).astype(np.uint8)
    rgba[..., 2] = (80 * (1 - t)).astype(np.uint8)
    rgba[..., 3] = np.where(p >= lo, 150, 0).astype(np.uint8)
    return rgba_png(rgba)


# ------------------------------------------------------------------------------- KML
def _coord(lat: float, lon: float, alt: float = 0.0) -> str:
    return f"{lon:.6f},{lat:.6f},{alt:.0f}"


def _circle(lat: float, lon: float, radius_m: float, n: int = 48) -> str:
    pts = [geo.destination(lat, lon, 360.0 * i / n, radius_m) for i in range(n + 1)]
    return " ".join(_coord(a, b) for a, b in pts)


def _placemark(name: str, desc: str, style: str, body: str) -> str:
    return (
        f"<Placemark><name>{escape(name)}</name><description>{escape(desc)}</description>"
        f"<styleUrl>#{style}</styleUrl>{body}</Placemark>"
    )


def _styles() -> str:
    out = []
    for level, abgr in THREAT_ABGR.items():
        out.append(
            f'<Style id="fix-{level}"><IconStyle><color>{abgr}</color>'
            "<scale>1.1</scale></IconStyle>"
            f"<LineStyle><color>{abgr}</color><width>2</width></LineStyle>"
            f"<PolyStyle><color>40{abgr[2:]}</color></PolyStyle></Style>"
        )
    for state, abgr in LINK_ABGR.items():
        out.append(
            f'<Style id="link-{state}"><LineStyle><color>{abgr}</color>'
            "<width>3</width></LineStyle></Style>"
        )
    out.append(
        '<Style id="own"><IconStyle><color>ffffd27f</color><scale>1.3</scale></IconStyle></Style>'
    )
    out.append('<Style id="blue"><IconStyle><color>ffffb87f</color></IconStyle></Style>')
    return "".join(out)


def _fmt_freq(hz: float) -> str:
    if hz >= 1e9:
        return f"{hz / 1e9:.3f} GHz"
    if hz >= 1e6:
        return f"{hz / 1e6:.2f} MHz"
    return f"{hz / 1e3:.0f} kHz"


def _track_folder(tracks: list[EmitterTrack], own: Position) -> str:
    items = []
    for t in tracks:
        if t.status == "lost":
            continue
        level = t.classification.threat
        style = f"fix-{level}"
        desc = (
            f"{t.classification.name} ({t.classification.emitter_class}), threat {level}, "
            f"{_fmt_freq(t.freq_hz)}, bw {_fmt_freq(t.bandwidth_hz)}, {t.power_dbm:.0f} dBm, "
            f"hits {t.hits}, status {t.status}"
        )
        if t.est_eirp_dbm is not None:
            desc += f", est. EIRP {t.est_eirp_dbm:.0f} dBm"
        parts = []
        if t.geo is not None:
            g = t.geo
            parts.append(
                _placemark(
                    f"{t.id} {t.classification.name}",
                    desc + f"; fix ±{g.error_radius_m / 1000:.1f} km from {g.n_bearings} bearings",
                    style,
                    "<Point><coordinates>"
                    f"{_coord(g.position.lat, g.position.lon)}</coordinates></Point>",
                )
            )
            parts.append(
                _placemark(
                    f"{t.id} error radius",
                    f"{g.error_radius_m:.0f} m",
                    style,
                    "<Polygon><outerBoundaryIs><LinearRing><coordinates>"
                    f"{_circle(g.position.lat, g.position.lon, g.error_radius_m)}"
                    "</coordinates></LinearRing></outerBoundaryIs></Polygon>",
                )
            )
        if t.bearing_deg is not None:
            end = geo.destination(own.lat, own.lon, t.bearing_deg, BEARING_LENGTH_M)
            parts.append(
                _placemark(
                    f"{t.id} bearing {t.bearing_deg:03.0f}",
                    desc,
                    style,
                    "<LineString><tessellate>1</tessellate><coordinates>"
                    f"{_coord(own.lat, own.lon)} {_coord(end[0], end[1])}"
                    "</coordinates></LineString>",
                )
            )
        if parts:
            items.append(f"<Folder><name>{escape(t.id)}</name>{''.join(parts)}</Folder>")
    return f"<Folder><name>Emitter tracks</name>{''.join(items)}</Folder>"


def _blue_folder(blue: BlueNetwork, links: list[LinkStatus], own: Position) -> str:
    items = []
    for n in blue.nodes:
        pos = own if n.kind == "ownship" else n.position
        if pos is None:
            continue
        items.append(
            _placemark(
                n.name,
                f"{n.kind} {n.id}",
                "own" if n.kind == "ownship" else "blue",
                f"<Point><coordinates>{_coord(pos.lat, pos.lon)}</coordinates></Point>",
            )
        )
    for ls in links:
        items.append(
            _placemark(
                ls.name,
                f"{ls.tx} -> {ls.rx}, {ls.state}, margin {ls.margin_db:+.0f} dB, "
                f"SINR {ls.sinr_db:.0f} dB",
                f"link-{ls.state}",
                f"<LineString><tessellate>1</tessellate><coordinates>"
                f"{_coord(ls.tx_position.lat, ls.tx_position.lon)} "
                f"{_coord(ls.rx_position.lat, ls.rx_position.lon)}</coordinates></LineString>",
            )
        )
    return f"<Folder><name>Blue network</name>{''.join(items)}</Folder>"


def _coverage_overlay(grid: CoverageGrid, href: str, label: str) -> str:
    b = grid.bounds
    return (
        f"<GroundOverlay><name>{escape(label)}</name>"
        f"<description>Received power above {grid.threshold_dbm:.0f} dBm for EIRP "
        f"{grid.eirp_dbm:.0f} dBm at {_fmt_freq(grid.freq_hz)}, receiver {grid.rx_alt_m:.0f} m "
        f"{grid.rx_alt_ref}; covered fraction {grid.covered_fraction:.2f}</description>"
        f"<Icon><href>{href}</href></Icon>"
        f"<LatLonBox><north>{b.north:.6f}</north><south>{b.south:.6f}</south>"
        f"<east>{b.east:.6f}</east><west>{b.west:.6f}</west></LatLonBox></GroundOverlay>"
    )


def build_kml(
    state: EngineState, coverage: CoverageGrid | None = None, coverage_label: str = "Coverage"
) -> str:
    own = state.ownship.position
    stamp = datetime.fromtimestamp(state.time, UTC).strftime("%Y-%m-%d %H:%M:%SZ")
    desc = (
        f"EW Suite picture at {stamp}. Data source: {state.source.upper()}. "
        f"Scenario {state.scenario}. "
        + ("Replayed recording, not live. " if state.source == "replay" else "")
        + ("Simulated receiver, not live. " if state.source == "simulation" else "")
    )
    own_pm = _placemark(
        "Ownship",
        f"heading {state.ownship.heading_deg:03.0f}, {state.ownship.speed_mps * 1.94384:.0f} kt, "
        f"{own.alt_m:.0f} m MSL",
        "own",
        "<Point><altitudeMode>absolute</altitudeMode><coordinates>"
        f"{_coord(own.lat, own.lon, own.alt_m)}</coordinates></Point>",
    )
    body = [
        own_pm,
        _track_folder(state.tracks, own),
        _blue_folder(state.blue, state.links, own),
    ]
    if coverage is not None:
        body.append(_coverage_overlay(coverage, "coverage.png", coverage_label))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
        f"<name>EW Suite {stamp} [{state.source}]</name><description>{escape(desc)}</description>"
        f"{_styles()}{''.join(body)}</Document></kml>"
    )


def build_kmz(
    state: EngineState, coverage: CoverageGrid | None = None, coverage_label: str = "Coverage"
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("doc.kml", build_kml(state, coverage, coverage_label))
        if coverage is not None:
            z.writestr("coverage.png", coverage_png(coverage))
    return buf.getvalue()
