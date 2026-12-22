"""Emitter track management, classification refresh and bearing-only geolocation."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum

from . import geo
from .classifier import classify, is_threat
from .models import (
    THREAT_RANK,
    Classification,
    ClockSource,
    Detection,
    EmitterTrack,
    GeoFix,
    GeoMethod,
    NodeReport,
    Ownship,
    Position,
    PulseParams,
    SignalLibraryEntry,
    TrackStatus,
)
from .propagation import PropagationModel

# Antenna height assumed for an emitter whose fix is on the ground; used for the EIRP estimate.
ASSUMED_EMITTER_AGL_M = 10.0


class TrackEventKind(StrEnum):
    CONFIRMED = "confirmed"
    THREAT = "threat"
    LOST = "lost"
    DROPPED = "dropped"
    GEO_FIX = "geo_fix"


@dataclass
class TrackEvent:
    kind: TrackEventKind
    track: EmitterTrack


@dataclass
class _Track:
    id: str
    freq_hz: float
    bandwidth_hz: float
    power_dbm: float
    bearing_deg: float | None
    pulse: PulseParams | None
    classification: Classification
    first_seen: float
    last_seen: float
    hits: int = 1
    status: TrackStatus = TrackStatus.TENTATIVE
    geo: GeoFix | None = None
    threat_alerted: bool = False
    geo_alerted: bool = False
    est_eirp_dbm: float | None = None
    los: bool | None = None
    node_ids: set[str] = field(default_factory=set)
    ambiguous_bearings: int = 0
    last_toa: tuple[float, float, float] | None = None  # (lat, lon, toa_s) at this node
    # Two minutes of bearings at 5 Hz: a long baseline for a moving platform while still
    # tracking slowly moving emitters.
    bearing_obs: deque[tuple[float, float, float]] = field(
        default_factory=lambda: deque(maxlen=600)
    )
    power_hist: deque[float] = field(default_factory=lambda: deque(maxlen=150))

    @property
    def peak_power_dbm(self) -> float | None:
        return max(self.power_hist) if self.power_hist else None

    def to_model(self) -> EmitterTrack:
        return EmitterTrack(
            id=self.id,
            status=self.status,
            freq_hz=self.freq_hz,
            bandwidth_hz=self.bandwidth_hz,
            power_dbm=self.power_dbm,
            bearing_deg=self.bearing_deg,
            pulse=self.pulse,
            classification=self.classification,
            hits=self.hits,
            first_seen=self.first_seen,
            last_seen=self.last_seen,
            geo=self.geo,
            peak_power_dbm=self.peak_power_dbm,
            est_eirp_dbm=self.est_eirp_dbm,
            los=self.los,
            node_ids=sorted(self.node_ids),
            ambiguous_bearings=self.ambiguous_bearings,
        )


def _circular_ema(prev: float, new: float, alpha: float) -> float:
    d = (new - prev + 180.0) % 360.0 - 180.0
    return geo.wrap_deg(prev + alpha * d)


class Tracker:
    def __init__(
        self,
        library: list[SignalLibraryEntry],
        *,
        confirm_hits: int = 3,
        lost_after_s: float = 5.0,
        drop_after_s: float = 60.0,
        freq_tol_frac: float = 0.003,
        bearing_tol_deg: float = 20.0,
        min_geo_bearings: int = 6,
        min_geo_baseline_m: float = 2500.0,
        max_geo_error_m: float = 50_000.0,
        max_geo_error_frac: float = 0.5,
        propagation: PropagationModel | None = None,
        node_id: str = "node-1",
        clock_sigma_s: float | None = None,
    ) -> None:
        self.library = library
        self.node_id = node_id
        self.clock_sigma_s = clock_sigma_s
        self.propagation = propagation
        self.max_geo_error_m = max_geo_error_m
        self.max_geo_error_frac = max_geo_error_frac
        self.confirm_hits = confirm_hits
        self.lost_after_s = lost_after_s
        self.drop_after_s = drop_after_s
        self.freq_tol_frac = freq_tol_frac
        self.bearing_tol_deg = bearing_tol_deg
        self.min_geo_bearings = min_geo_bearings
        self.min_geo_baseline_m = min_geo_baseline_m
        self._tracks: dict[str, _Track] = {}
        self._seq = 0

    # ------------------------------------------------------------- queries
    @property
    def tracks(self) -> list[EmitterTrack]:
        return [t.to_model() for t in self._tracks.values()]

    def get(self, track_id: str) -> EmitterTrack | None:
        t = self._tracks.get(track_id)
        return t.to_model() if t else None

    def reset(self) -> None:
        self._tracks.clear()
        self._seq = 0

    # -------------------------------------------------------------- update
    def update(
        self,
        detections: list[Detection],
        ownship: Ownship,
        now: float,
        bin_width_hz: float,
    ) -> list[TrackEvent]:
        events: list[TrackEvent] = []
        unmatched = list(range(len(detections)))

        # Greedy association: closest frequency first.
        pairs: list[tuple[float, str, int]] = []
        for tid, tr in self._tracks.items():
            for i, det in enumerate(detections):
                df = abs(det.freq_hz - tr.freq_hz)
                tol = max(self.freq_tol_frac * tr.freq_hz, 2.0 * bin_width_hz, tr.bandwidth_hz)
                if df > tol:
                    continue
                if (
                    det.bearing_deg is not None
                    and tr.bearing_deg is not None
                    and geo.angular_diff_deg(det.bearing_deg, tr.bearing_deg) > self.bearing_tol_deg
                ):
                    continue
                pairs.append((df / tol, tid, i))
        pairs.sort()
        assigned_tracks: set[str] = set()
        for _, tid, i in pairs:
            if tid in assigned_tracks or i not in unmatched:
                continue
            assigned_tracks.add(tid)
            unmatched.remove(i)
            events.extend(self._update_track(self._tracks[tid], detections[i], ownship, now))

        for i in unmatched:
            self._new_track(detections[i], ownship, now)

        # Age out.
        for tid in list(self._tracks):
            tr = self._tracks[tid]
            if tid in assigned_tracks:
                continue
            age = now - tr.last_seen
            if tr.status != TrackStatus.LOST and age > self.lost_after_s:
                tr.status = TrackStatus.LOST
                if tr.hits >= self.confirm_hits:
                    events.append(TrackEvent(TrackEventKind.LOST, tr.to_model()))
            if age > self.drop_after_s:
                events.append(TrackEvent(TrackEventKind.DROPPED, tr.to_model()))
                del self._tracks[tid]
        return events

    # ------------------------------------------------------------ internals
    def _new_track(self, det: Detection, ownship: Ownship, now: float) -> None:
        self._seq += 1
        tr = _Track(
            id=f"E-{self._seq:03d}",
            freq_hz=det.freq_hz,
            bandwidth_hz=det.bandwidth_hz,
            power_dbm=det.power_dbm,
            bearing_deg=det.bearing_deg,
            pulse=det.pulse,
            classification=classify(det, self.library),
            first_seen=now,
            last_seen=now,
        )
        tr.power_hist.append(det.power_dbm)
        tr.node_ids.add(self.node_id)
        self._record_bearing(tr, det, ownship, now)
        self._tracks[tr.id] = tr

    def _update_track(
        self, tr: _Track, det: Detection, ownship: Ownship, now: float
    ) -> list[TrackEvent]:
        events: list[TrackEvent] = []
        tr.freq_hz += 0.3 * (det.freq_hz - tr.freq_hz)
        tr.bandwidth_hz += 0.3 * (det.bandwidth_hz - tr.bandwidth_hz)
        tr.power_dbm += 0.5 * (det.power_dbm - tr.power_dbm)
        tr.power_hist.append(det.power_dbm)
        if det.bearing_deg is not None:
            tr.bearing_deg = (
                det.bearing_deg
                if tr.bearing_deg is None
                else _circular_ema(tr.bearing_deg, det.bearing_deg, 0.35)
            )
        if det.pulse is not None:
            if tr.pulse is None:
                tr.pulse = det.pulse
            else:
                tr.pulse = PulseParams(
                    pri_us=tr.pulse.pri_us + 0.3 * (det.pulse.pri_us - tr.pulse.pri_us),
                    pw_us=tr.pulse.pw_us + 0.3 * (det.pulse.pw_us - tr.pulse.pw_us),
                )
        tr.hits += 1
        tr.last_seen = now
        tr.node_ids.add(self.node_id)
        if tr.status == TrackStatus.LOST:
            confirmed = tr.hits >= self.confirm_hits
            tr.status = TrackStatus.CONFIRMED if confirmed else TrackStatus.TENTATIVE

        # Re-classify with the smoothed parameters.
        smoothed = Detection(
            freq_hz=tr.freq_hz,
            bandwidth_hz=tr.bandwidth_hz,
            power_dbm=tr.power_dbm,
            bearing_deg=tr.bearing_deg,
            pulse=tr.pulse,
        )
        new_cls = classify(smoothed, self.library)
        if new_cls.confidence >= tr.classification.confidence or (
            THREAT_RANK[new_cls.threat] > THREAT_RANK[tr.classification.threat]
        ):
            tr.classification = new_cls

        if tr.status == TrackStatus.TENTATIVE and tr.hits >= self.confirm_hits:
            tr.status = TrackStatus.CONFIRMED
            events.append(TrackEvent(TrackEventKind.CONFIRMED, tr.to_model()))

        if (
            tr.status == TrackStatus.CONFIRMED
            and not tr.threat_alerted
            and is_threat(tr.classification)
        ):
            tr.threat_alerted = True
            events.append(TrackEvent(TrackEventKind.THREAT, tr.to_model()))

        self._record_bearing(tr, det, ownship, now)
        if self._try_geolocate(tr):
            self._estimate_link(tr, ownship)
            if not tr.geo_alerted:
                tr.geo_alerted = True
                events.append(TrackEvent(TrackEventKind.GEO_FIX, tr.to_model()))
        return events

    def _estimate_link(self, tr: _Track, ownship: Ownship) -> None:
        """Back out the emitter's EIRP from peak received power and the modelled path loss."""
        if self.propagation is None or tr.geo is None:
            return
        fix = tr.geo.position
        loss = self.propagation.path_loss(
            fix.lat,
            fix.lon,
            self.propagation.msl(fix.lat, fix.lon, ASSUMED_EMITTER_AGL_M),
            ownship.position.lat,
            ownship.position.lon,
            ownship.position.alt_m,
            tr.freq_hz,
        )
        peak = tr.peak_power_dbm
        tr.est_eirp_dbm = round(peak + loss.total_db, 1) if peak is not None else None
        tr.los = loss.los

    def _record_bearing(self, tr: _Track, det: Detection, ownship: Ownship, now: float) -> None:
        if det.toa_s is not None:
            tr.last_toa = (ownship.position.lat, ownship.position.lon, det.toa_s)
        if det.bearing_deg is None:
            return
        if det.bearing_ambiguous:
            # A mirror or grating-lobe bearing would pull the fix to a phantom position.
            tr.ambiguous_bearings += 1
            return
        tr.bearing_obs.append((ownship.position.lat, ownship.position.lon, det.bearing_deg))

    def _try_geolocate(self, tr: _Track) -> bool:
        obs = list(tr.bearing_obs)
        if len(obs) < self.min_geo_bearings:
            return False
        baseline = geo.distance_m(obs[0][0], obs[0][1], obs[-1][0], obs[-1][1])
        if baseline < self.min_geo_baseline_m:
            return False
        # Thin to at most 120 observations to keep the solve cheap.
        step = max(1, math.ceil(len(obs) / 120))
        result = geo.triangulate(obs[::step])
        if result is None:
            return False
        lat, lon, err = result
        # Publish only fixes that are useful: bounded absolute error, and an error small
        # relative to the range so a poorly observable (near-radial) geometry waits for
        # the platform to open up a baseline instead of planting a misleading symbol.
        range_m = geo.distance_m(obs[-1][0], obs[-1][1], lat, lon)
        if err > self.max_geo_error_m or err > self.max_geo_error_frac * range_m:
            return False
        if (
            tr.geo is not None
            and tr.geo.method == GeoMethod.MULTI_NODE
            and err >= tr.geo.error_radius_m
        ):
            return False  # keep the tighter multi-node fix
        tr.geo = GeoFix(
            position=Position(lat=lat, lon=lon, alt_m=0.0),
            error_radius_m=round(err, 0),
            n_bearings=len(obs),
            method=GeoMethod.BEARINGS_ONLY,
            node_ids=[self.node_id],
        )
        return True

    # ------------------------------------------------------------ multi-node fusion
    def fuse_remote(
        self,
        reports: dict[str, NodeReport],
        ownship: Ownship,
        now: float,
        *,
        max_age_s: float = 10.0,
    ) -> list[TrackEvent]:
        """Triangulate each track from its latest local bearing plus matching, unambiguous
        bearings reported by other nodes within ``max_age_s``. A multi-node fix replaces the
        bearings-only fix when it is tighter or when there is none."""
        events: list[TrackEvent] = []
        fresh = [r for r in reports.values() if 0 <= now - r.time <= max_age_s]
        if not fresh:
            return events
        for tr in self._tracks.values():
            if tr.status == TrackStatus.LOST or not tr.bearing_obs:
                continue
            obs = [tr.bearing_obs[-1]]
            nodes = [self.node_id]
            for r in fresh:
                best = None
                best_df = float("inf")
                for b in r.bearings:
                    if b.ambiguous:
                        continue
                    df = abs(b.freq_hz - tr.freq_hz)
                    tol = max(self.freq_tol_frac * tr.freq_hz, tr.bandwidth_hz, b.bandwidth_hz)
                    if df <= tol and df < best_df:
                        best, best_df = b, df
                if best is not None:
                    obs.append((r.position.lat, r.position.lon, best.bearing_deg))
                    nodes.append(r.node_id)
            candidate = None
            if len(obs) >= 2:
                result = geo.triangulate(obs, time_ordered=False)
                if result is not None:
                    candidate = (*result, GeoMethod.MULTI_NODE, nodes, len(obs))
            tdoa = self._tdoa_candidate(tr, fresh, candidate)
            if tdoa is not None and (candidate is None or tdoa[2] < candidate[2]):
                candidate = tdoa
            if candidate is None:
                continue
            lat, lon, err, method, used, n_obs = candidate
            range_m = geo.distance_m(obs[0][0], obs[0][1], lat, lon)
            if err > self.max_geo_error_m or err > self.max_geo_error_frac * range_m:
                continue
            if tr.geo is not None and err >= tr.geo.error_radius_m:
                continue
            tr.geo = GeoFix(
                position=Position(lat=lat, lon=lon, alt_m=0.0),
                error_radius_m=round(err, 0),
                n_bearings=n_obs,
                method=method,
                node_ids=used,
            )
            tr.node_ids.update(used)
            self._estimate_link(tr, ownship)
            if not tr.geo_alerted:
                tr.geo_alerted = True
                events.append(TrackEvent(TrackEventKind.GEO_FIX, tr.to_model()))
        return events

    @staticmethod
    def _clock_sigma(source: ClockSource, uncertainty_s: float | None) -> float | None:
        """Timing sigma a node's clock supports for TDOA, or None when it cannot take part."""
        if uncertainty_s is not None:
            return uncertainty_s
        if source == ClockSource.SIMULATION:
            return 30e-9
        return None  # a free-running system clock is not usable for TDOA

    def _tdoa_candidate(
        self,
        tr: _Track,
        fresh: list[NodeReport],
        bearing_fix: tuple | None,
    ) -> tuple[float, float, float, GeoMethod, list[str], int] | None:
        """TDOA solution from this node plus every fresh node that reports a time of arrival
        on the track's signal with a usable clock. Needs three nodes in total."""
        if tr.last_toa is None:
            return None
        own_sigma = self.clock_sigma_s if self.clock_sigma_s is not None else 30e-9
        obs = [(tr.last_toa[0], tr.last_toa[1], tr.last_toa[2], own_sigma)]
        used = [self.node_id]
        for r in fresh:
            sigma = self._clock_sigma(r.clock_source, r.clock_uncertainty_s)
            if sigma is None:
                continue
            best = None
            best_df = float("inf")
            for b in r.bearings:
                if b.toa_s is None:
                    continue
                df = abs(b.freq_hz - tr.freq_hz)
                tol = max(self.freq_tol_frac * tr.freq_hz, tr.bandwidth_hz, b.bandwidth_hz)
                if df <= tol and df < best_df:
                    best, best_df = b, df
            if best is not None:
                obs.append((r.position.lat, r.position.lon, best.toa_s, sigma))
                used.append(r.node_id)
        if len(obs) < 3:
            return None
        # Arrival times must belong to the same emission: reject spreads a signal could not
        # cover between the nodes (no two nodes are further apart than this).
        span = max(o[2] for o in obs) - min(o[2] for o in obs)
        if span > 1.0e-2:
            return None
        init = (bearing_fix[0], bearing_fix[1]) if bearing_fix is not None else None
        result = geo.tdoa_fix(obs, init=init, max_range_m=400_000.0)
        if result is None:
            return None
        lat, lon, err = result
        return lat, lon, err, GeoMethod.TDOA, used, len(obs)
