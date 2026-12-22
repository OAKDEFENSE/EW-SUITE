"""Route exposure: where a planned route is illuminated by the emitters we have located.

The route is sampled every ``step_m`` metres. For each scored track (geolocated, with an
EIRP estimate) the received power along the route is computed with the terrain-aware
propagation model, exactly as the coverage map does for a grid, and samples above the
threshold count as exposed. Exposure is a one-way illumination proxy: being inside a
radar's footprint is necessary for it to see the platform, not sufficient.
"""

from __future__ import annotations

import math

import numpy as np

from . import geo
from .models import (
    THREAT_RANK,
    EmitterClass,
    EmitterExposure,
    EmitterTrack,
    RouteExposure,
    RouteExposureRequest,
    RouteSample,
    RouteSegment,
)
from .propagation import PropagationModel
from .radar import echo_snr_db
from .tracker import ASSUMED_EMITTER_AGL_M

RADAR_CLASSES = {
    EmitterClass.SURVEILLANCE_RADAR,
    EmitterClass.FIRE_CONTROL_RADAR,
    EmitterClass.NAVIGATION_RADAR,
}
KT = 0.514444


def sample_route(
    waypoints: list[tuple[float, float]], step_m: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Points every ``step_m`` along the legs plus every waypoint: (lats, lons, along_m)."""
    lats, lons, along = [waypoints[0][0]], [waypoints[0][1]], [0.0]
    total = 0.0
    for (a_lat, a_lon), (b_lat, b_lon) in zip(waypoints[:-1], waypoints[1:], strict=True):
        leg = geo.distance_m(a_lat, a_lon, b_lat, b_lon)
        brg = geo.bearing_deg(a_lat, a_lon, b_lat, b_lon)
        n = int(leg // step_m)
        for i in range(1, n + 1):
            d = i * step_m
            if leg - d < 1e-6:
                break
            lat, lon = geo.destination(a_lat, a_lon, brg, d)
            lats.append(lat)
            lons.append(lon)
            along.append(total + d)
        total += leg
        lats.append(b_lat)
        lons.append(b_lon)
        along.append(total)
    return np.asarray(lats), np.asarray(lons), np.asarray(along)


def _segments(along: np.ndarray, exposed: np.ndarray, power: np.ndarray) -> list[RouteSegment]:
    out: list[RouteSegment] = []
    start = None
    peak = -math.inf
    for i, flag in enumerate(exposed):
        if flag and start is None:
            start, peak = i, power[i]
        elif flag:
            peak = max(peak, power[i])
        elif start is not None:
            out.append(
                RouteSegment(
                    start_m=float(along[start]), end_m=float(along[i]), peak_dbm=float(peak)
                )
            )
            start = None
    if start is not None:
        out.append(
            RouteSegment(start_m=float(along[start]), end_m=float(along[-1]), peak_dbm=float(peak))
        )
    return out


def route_exposure(
    req: RouteExposureRequest,
    tracks: list[EmitterTrack],
    propagation: PropagationModel,
    default_threshold_dbm: float,
) -> RouteExposure:
    lats, lons, along = sample_route(req.waypoints, req.step_m)
    length = float(along[-1])
    speed = req.speed_kt * KT
    times = along / speed
    if req.alt_ref == "agl":
        rx_alt = propagation.terrain.elevation(lats, lons) + req.alt_m
    else:
        rx_alt = np.full(lats.shape, req.alt_m)
    threshold = req.threshold_dbm if req.threshold_dbm is not None else default_threshold_dbm
    detection = req.rcs_m2 is not None

    if req.track_ids is None:
        chosen = [t for t in tracks if t.classification.emitter_class in RADAR_CLASSES]
    else:
        wanted = set(req.track_ids)
        chosen = [t for t in tracks if t.id in wanted]
    skipped = [t.id for t in chosen if t.geo is None or t.est_eirp_dbm is None]
    scored = [t for t in chosen if t.geo is not None and t.est_eirp_dbm is not None]

    # Spacing between consecutive samples, attributed to each sample's exposure.
    spacing = np.diff(along, prepend=along[0])
    max_dbm = np.full(lats.shape, -math.inf)
    exposed_by: list[list[str]] = [[] for _ in range(lats.size)]
    emitters: list[EmitterExposure] = []
    score = 0.0
    for t in scored:
        assert t.geo is not None and t.est_eirp_dbm is not None
        tx_alt = propagation.msl(t.geo.position.lat, t.geo.position.lon, ASSUMED_EMITTER_AGL_M)
        if detection:
            assert req.rcs_m2 is not None
            assumptions = req.radar
            if t.pulse is not None and t.pulse.pw_us > 0 and req.radar.bandwidth_hz == 1e6:
                assumptions = req.radar.model_copy(update={"bandwidth_hz": 1e6 / t.pulse.pw_us})
            # Score as SNR margin so "power" and the threshold share one scale.
            power = (
                echo_snr_db(
                    propagation,
                    t.geo.position.lat,
                    t.geo.position.lon,
                    tx_alt,
                    t.est_eirp_dbm,
                    t.freq_hz,
                    lats,
                    lons,
                    rx_alt,
                    req.rcs_m2,
                    assumptions,
                )
                - assumptions.required_snr_db
            )
            exposed = power >= 0.0
        else:
            power = propagation.received_power_grid(
                t.geo.position.lat,
                t.geo.position.lon,
                tx_alt,
                t.est_eirp_dbm,
                t.freq_hz,
                lats,
                lons,
                rx_alt,
            )
            exposed = power >= threshold
        exposed_m = float(spacing[exposed].sum())
        fraction = exposed_m / length if length > 0 else 0.0
        for i in np.flatnonzero(exposed):
            exposed_by[i].append(t.id)
        max_dbm = np.maximum(max_dbm, power)
        first = float(along[exposed][0]) if exposed.any() else None
        emitters.append(
            EmitterExposure(
                track_id=t.id,
                name=t.classification.name,
                emitter_class=t.classification.emitter_class,
                threat=t.classification.threat,
                exposed_fraction=fraction,
                exposed_m=exposed_m,
                exposed_s=exposed_m / speed,
                first_exposed_m=first,
                peak_dbm=float(power.max()) if exposed.any() else None,
                segments=_segments(along, exposed, power),
            )
        )
        score += fraction * THREAT_RANK[t.classification.threat]
    any_exposed = np.array([bool(e) for e in exposed_by])
    exposed_total_m = float(spacing[any_exposed].sum())
    emitters.sort(key=lambda e: (-THREAT_RANK[e.threat], -e.exposed_fraction))
    samples = [
        RouteSample(
            lat=float(lats[i]),
            lon=float(lons[i]),
            along_m=float(along[i]),
            time_s=float(times[i]),
            max_dbm=None if not scored else float(max_dbm[i]),
            exposed_by=exposed_by[i],
        )
        for i in range(lats.size)
    ]
    return RouteExposure(
        basis="detection" if detection else "illumination",
        rcs_m2=req.rcs_m2,
        radar=req.radar if detection else None,
        length_m=length,
        duration_s=length / speed,
        threshold_dbm=0.0 if detection else threshold,
        alt_m=req.alt_m,
        alt_ref=req.alt_ref,
        exposed_fraction=exposed_total_m / length if length > 0 else 0.0,
        exposed_s=exposed_total_m / speed,
        score=score,
        emitters=emitters,
        samples=samples,
        scored_tracks=len(scored),
        skipped_tracks=skipped,
    )
