"""Headless recorder: ``python -m ew_core.record --scenario littoral_patrol --duration 120``.

Runs the engine without the API and writes a recording the console can replay. Useful for
producing repeatable demonstration material and test fixtures.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .engine import Engine
from .library import load_library_file
from .recorder import Recorder, default_name, safe_name


def record(
    *,
    scenario: str,
    duration_s: float,
    out: Path,
    tick_hz: float = 5.0,
    seed: int | None = None,
    terrain: str = "synthetic",
    library: str | None = None,
    start_time: float | None = None,
) -> Recorder:
    engine = Engine(
        scenario,
        seed=seed,
        terrain=terrain,
        library=load_library_file(library) if library else None,
        start_time=start_time,
    )
    rec = Recorder(out, scenario=scenario, source=engine.source, tick_hz=tick_hz)
    dt = 1.0 / tick_hz
    n = int(round(duration_s * tick_hz))
    for _ in range(n):
        alerts = engine.tick(dt)
        state = engine.state().model_dump(mode="json")
        rec.write(state, [a.model_dump(mode="json") for a in alerts])
    rec.close()
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--scenario", default="littoral_patrol")
    ap.add_argument("--duration", type=float, default=120.0, help="seconds of scenario time")
    ap.add_argument("--tick-hz", type=float, default=5.0)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--terrain", default="synthetic")
    ap.add_argument("--library", default=None, help="signal library JSON file")
    ap.add_argument("--dir", default="recordings", help="output directory")
    ap.add_argument("--name", default=None, help="file name (default: <scenario>-<utc>.jsonl.gz)")
    args = ap.parse_args(argv)
    name = safe_name(args.name) if args.name else default_name(args.scenario)
    out = Path(args.dir) / name
    rec = record(
        scenario=args.scenario,
        duration_s=args.duration,
        out=out,
        tick_hz=args.tick_hz,
        seed=args.seed,
        terrain=args.terrain,
        library=args.library,
    )
    print(
        f"wrote {out} ({rec.frames} frames, {rec.duration_s:.0f} s, {rec.bytes / 1e6:.1f} MB, "
        f"source={rec.source})",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
