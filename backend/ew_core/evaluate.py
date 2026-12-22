"""Batch evaluation of the ESM pipeline against simulation truth.

``python -m ew_core.evaluate --scenario littoral_patrol --trials 10 --duration 120``

Each trial runs the engine headlessly with its own RNG seed (noise, DF error, pulse jitter)
and optionally a random offset of every emitter's position, then scores each simulated
emitter: was it confirmed, how long after it came on air, was it classified correctly, was it
geolocated, how far the fix was from the truth position, and whether the reported error
radius actually contained the truth. Confirmed tracks that match no emitter count as false
tracks.

Everything here is scored against the simulation, so every result is labelled
``source="simulation"``. It says how the software behaves on synthetic data, not how a
receiver performs in the field.
"""

from __future__ import annotations

import argparse
import csv
import statistics
import sys
from pathlib import Path

import numpy as np
from pydantic import BaseModel, Field

from . import geo
from .engine import Engine
from .library import load_library_file
from .models import EmitterClass, EmitterTrack, TrackStatus
from .simulation import SimEmitter


class EmitterResult(BaseModel):
    emitter_id: str
    name: str
    truth_class: EmitterClass | None
    freq_hz: float
    on_air_s: float = Field(description="Scenario time the emitter started transmitting")
    truth_range_m: float = Field(description="Range from ownship at the end of the trial")
    detected: bool
    track_id: str | None = None
    detect_latency_s: float | None = Field(
        default=None, description="Seconds from on-air to a confirmed track"
    )
    classified_as: EmitterClass | None = None
    class_correct: bool | None = None
    geolocated: bool = False
    fix_latency_s: float | None = Field(
        default=None, description="Seconds from on-air to first fix"
    )
    first_fix_error_m: float | None = None
    fix_error_m: float | None = Field(default=None, description="Error of the last fix")
    reported_radius_m: float | None = Field(
        default=None, description="Radius claimed by the last fix"
    )
    within_radius: bool | None = Field(
        default=None, description="Whether the truth position lay inside the reported radius"
    )


class TrialResult(BaseModel):
    seed: int
    duration_s: float
    emitters: list[EmitterResult]
    false_tracks: list[str] = Field(description="Confirmed track ids that match no emitter")
    tracks_total: int


class EmitterSummary(BaseModel):
    emitter_id: str
    name: str
    truth_class: EmitterClass | None
    trials: int
    detection_rate: float
    median_detect_latency_s: float | None
    classification_accuracy: float | None
    geolocation_rate: float
    median_fix_error_m: float | None
    radius_containment: float | None


class BatchSummary(BaseModel):
    source: str = "simulation"
    scenario: str
    trials: int
    duration_s: float
    tick_hz: float
    terrain: str
    placement_jitter_m: float
    emitters_per_trial: int
    detection_rate: float
    median_detect_latency_s: float | None
    p90_detect_latency_s: float | None
    classification_accuracy: float | None = Field(description="Over detected emitters")
    geolocation_rate: float = Field(description="Over detected emitters")
    median_fix_latency_s: float | None
    median_fix_error_m: float | None
    p90_fix_error_m: float | None
    radius_containment: float | None = Field(
        description="Fraction of final fixes whose reported radius contained the truth"
    )
    false_tracks_per_trial: float
    per_emitter: list[EmitterSummary]


class BatchResult(BaseModel):
    summary: BatchSummary
    trials: list[TrialResult]


# ------------------------------------------------------------------ helpers


def _median(xs: list[float]) -> float | None:
    return statistics.median(xs) if xs else None


def _p90(xs: list[float]) -> float | None:
    return float(np.percentile(xs, 90)) if xs else None


def _rate(flags: list[bool]) -> float | None:
    return sum(flags) / len(flags) if flags else None


def _jitter_emitters(emitters: list[SimEmitter], jitter_m: float, rng: np.random.Generator) -> None:
    for e in emitters:
        brg = float(rng.uniform(0.0, 360.0))
        dist = float(rng.uniform(0.0, jitter_m))
        e.lat, e.lon = geo.destination(e.lat, e.lon, brg, dist)


def _match(
    track: EmitterTrack, emitters: list[SimEmitter], bin_width_hz: float
) -> SimEmitter | None:
    """The emitter whose carrier is nearest the track frequency, within its half bandwidth."""
    best: SimEmitter | None = None
    best_off = float("inf")
    for e in emitters:
        off = abs(track.freq_hz - e.freq_hz)
        if off <= e.bandwidth_hz / 2 + 2 * bin_width_hz and off < best_off:
            best, best_off = e, off
    return best


# ------------------------------------------------------------------ trial


def run_trial(
    scenario: str,
    *,
    duration_s: float,
    seed: int,
    tick_hz: float = 5.0,
    terrain: str = "synthetic",
    library: str | None = None,
    placement_jitter_m: float = 0.0,
) -> TrialResult:
    engine = Engine(
        scenario,
        seed=seed,
        start_time=0.0,
        terrain=terrain,
        library=load_library_file(library) if library else None,
    )
    emitters = engine.env.scenario.emitters
    if placement_jitter_m > 0:
        _jitter_emitters(emitters, placement_jitter_m, np.random.default_rng(seed + 10_000))
    by_id = {e.id: e for e in emitters}
    results = {
        e.id: EmitterResult(
            emitter_id=e.id,
            name=e.name,
            truth_class=e.truth_class,
            freq_hz=e.freq_hz,
            on_air_s=max(0.0, e.start_time_s),
            truth_range_m=0.0,
            detected=False,
        )
        for e in emitters
    }
    false_tracks: set[str] = set()
    dt = 1.0 / tick_hz
    n = int(round(duration_s * tick_hz))
    bin_w = engine.receiver.bin_width_hz
    for _ in range(n):
        engine.tick(dt)
        now = engine.time
        for tr in engine.tracks:
            e = _match(tr, emitters, bin_w)
            if e is None:
                if tr.status == TrackStatus.CONFIRMED:
                    false_tracks.add(tr.id)
                continue
            r = results[e.id]
            if tr.status == TrackStatus.CONFIRMED and not r.detected:
                r.detected = True
                r.track_id = tr.id
                r.detect_latency_s = now - r.on_air_s
            if r.detected and tr.id == r.track_id:
                r.classified_as = tr.classification.emitter_class
                if tr.geo is not None:
                    err = geo.distance_m(tr.geo.position.lat, tr.geo.position.lon, e.lat, e.lon)
                    if not r.geolocated:
                        r.geolocated = True
                        r.fix_latency_s = now - r.on_air_s
                        r.first_fix_error_m = err
                    r.fix_error_m = err
                    r.reported_radius_m = tr.geo.error_radius_m
                    r.within_radius = err <= tr.geo.error_radius_m
    own = engine.env.ownship()
    for r in results.values():
        e = by_id[r.emitter_id]
        r.truth_range_m = geo.distance_m(own.position.lat, own.position.lon, e.lat, e.lon)
        if r.detected and e.truth_class is not None and r.classified_as is not None:
            r.class_correct = r.classified_as == e.truth_class
    return TrialResult(
        seed=seed,
        duration_s=duration_s,
        emitters=list(results.values()),
        false_tracks=sorted(false_tracks),
        tracks_total=len(engine.tracks),
    )


# ------------------------------------------------------------------ batch


def summarise(
    trials: list[TrialResult],
    *,
    scenario: str,
    tick_hz: float,
    terrain: str,
    placement_jitter_m: float,
) -> BatchSummary:
    rows = [r for t in trials for r in t.emitters]
    detected = [r for r in rows if r.detected]
    located = [r for r in detected if r.geolocated]
    classed = [r for r in detected if r.class_correct is not None]
    per_emitter: list[EmitterSummary] = []
    for eid in dict.fromkeys(r.emitter_id for r in rows):
        rs = [r for r in rows if r.emitter_id == eid]
        det = [r for r in rs if r.detected]
        loc = [r for r in det if r.geolocated]
        cls = [r for r in det if r.class_correct is not None]
        per_emitter.append(
            EmitterSummary(
                emitter_id=eid,
                name=rs[0].name,
                truth_class=rs[0].truth_class,
                trials=len(rs),
                detection_rate=len(det) / len(rs),
                median_detect_latency_s=_median(
                    [r.detect_latency_s for r in det if r.detect_latency_s is not None]
                ),
                classification_accuracy=_rate([bool(r.class_correct) for r in cls]),
                geolocation_rate=len(loc) / len(det) if det else 0.0,
                median_fix_error_m=_median(
                    [r.fix_error_m for r in loc if r.fix_error_m is not None]
                ),
                radius_containment=_rate([bool(r.within_radius) for r in loc]),
            )
        )
    latencies = [r.detect_latency_s for r in detected if r.detect_latency_s is not None]
    errors = [r.fix_error_m for r in located if r.fix_error_m is not None]
    return BatchSummary(
        scenario=scenario,
        trials=len(trials),
        duration_s=trials[0].duration_s if trials else 0.0,
        tick_hz=tick_hz,
        terrain=terrain,
        placement_jitter_m=placement_jitter_m,
        emitters_per_trial=len(trials[0].emitters) if trials else 0,
        detection_rate=len(detected) / len(rows) if rows else 0.0,
        median_detect_latency_s=_median(latencies),
        p90_detect_latency_s=_p90(latencies),
        classification_accuracy=_rate([bool(r.class_correct) for r in classed]),
        geolocation_rate=len(located) / len(detected) if detected else 0.0,
        median_fix_latency_s=_median(
            [r.fix_latency_s for r in located if r.fix_latency_s is not None]
        ),
        median_fix_error_m=_median(errors),
        p90_fix_error_m=_p90(errors),
        radius_containment=_rate([bool(r.within_radius) for r in located]),
        false_tracks_per_trial=sum(len(t.false_tracks) for t in trials) / len(trials)
        if trials
        else 0.0,
        per_emitter=per_emitter,
    )


def run_batch(
    scenario: str,
    *,
    trials: int,
    duration_s: float,
    seed: int = 1,
    tick_hz: float = 5.0,
    terrain: str = "synthetic",
    library: str | None = None,
    placement_jitter_m: float = 0.0,
) -> BatchResult:
    results = [
        run_trial(
            scenario,
            duration_s=duration_s,
            seed=seed + i,
            tick_hz=tick_hz,
            terrain=terrain,
            library=library,
            placement_jitter_m=placement_jitter_m,
        )
        for i in range(trials)
    ]
    summary = summarise(
        results,
        scenario=scenario,
        tick_hz=tick_hz,
        terrain=terrain,
        placement_jitter_m=placement_jitter_m,
    )
    return BatchResult(summary=summary, trials=results)


# ------------------------------------------------------------------ reporting


def _fmt(v: float | None, unit: str = "", digits: int = 1) -> str:
    return "—" if v is None else f"{v:.{digits}f}{unit}"


def _pct(v: float | None) -> str:
    return "—" if v is None else f"{100 * v:.0f}%"


def format_report(result: BatchResult) -> str:
    s = result.summary
    lines = [
        f"SIMULATION RESULTS: {s.scenario}, {s.trials} trial(s) x {s.duration_s:.0f} s at "
        f"{s.tick_hz:g} Hz, terrain {s.terrain}, placement jitter {s.placement_jitter_m:.0f} m",
        "Scored against simulation truth. Not a measurement of any receiver or live signal.",
        "",
        f"{'emitter':<16}{'class':<20}{'det':>6}{'lat s':>8}{'cls':>6}{'geo':>6}"
        f"{'err m':>10}{'in-rad':>8}",
    ]
    for e in s.per_emitter:
        lines.append(
            f"{e.emitter_id:<16}{(e.truth_class or '—'):<20}{_pct(e.detection_rate):>6}"
            f"{_fmt(e.median_detect_latency_s):>8}{_pct(e.classification_accuracy):>6}"
            f"{_pct(e.geolocation_rate):>6}{_fmt(e.median_fix_error_m, '', 0):>10}"
            f"{_pct(e.radius_containment):>8}"
        )
    lines += [
        "",
        f"detection rate {_pct(s.detection_rate)} of {s.emitters_per_trial} emitters/trial; "
        f"latency median {_fmt(s.median_detect_latency_s, ' s')}, "
        f"p90 {_fmt(s.p90_detect_latency_s, ' s')}",
        f"classification accuracy {_pct(s.classification_accuracy)} of detected",
        f"geolocation rate {_pct(s.geolocation_rate)} of detected; first fix median "
        f"{_fmt(s.median_fix_latency_s, ' s')}; final error median "
        f"{_fmt(s.median_fix_error_m, ' m', 0)}, p90 {_fmt(s.p90_fix_error_m, ' m', 0)}; "
        f"reported radius contained truth {_pct(s.radius_containment)}",
        f"false confirmed tracks {s.false_tracks_per_trial:.2f} per trial",
    ]
    return "\n".join(lines)


def write_csv(result: BatchResult, path: Path) -> None:
    fields = list(EmitterResult.model_fields)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["source", "scenario", "seed", *fields])
        for t in result.trials:
            for r in t.emitters:
                w.writerow(
                    ["simulation", result.summary.scenario, t.seed]
                    + [getattr(r, f) for f in fields]
                )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--scenario", default="littoral_patrol")
    ap.add_argument("--trials", type=int, default=5)
    ap.add_argument("--duration", type=float, default=120.0, help="seconds of scenario time")
    ap.add_argument("--seed", type=int, default=1, help="first seed; trial i uses seed+i")
    ap.add_argument("--tick-hz", type=float, default=5.0)
    ap.add_argument("--terrain", default="synthetic")
    ap.add_argument("--library", default=None, help="signal library JSON file")
    ap.add_argument(
        "--jitter-m", type=float, default=0.0, help="random offset of each emitter per trial"
    )
    ap.add_argument("--json", type=Path, default=None, help="write the full result as JSON")
    ap.add_argument("--csv", type=Path, default=None, help="write per-emitter rows as CSV")
    args = ap.parse_args(argv)
    result = run_batch(
        args.scenario,
        trials=args.trials,
        duration_s=args.duration,
        seed=args.seed,
        tick_hz=args.tick_hz,
        terrain=args.terrain,
        library=args.library,
        placement_jitter_m=args.jitter_m,
    )
    print(format_report(result))
    if args.json:
        args.json.write_text(result.model_dump_json(indent=1), encoding="utf-8")
        print(f"wrote {args.json}", file=sys.stderr)
    if args.csv:
        write_csv(result, args.csv)
        print(f"wrote {args.csv}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
