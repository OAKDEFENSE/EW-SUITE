"""Record the state stream to disk and play it back.

A recording is a JSON Lines file. The first line is a header, each following line is one
state frame exactly as it went out on the WebSocket, and the last line is an end marker:

    {"type": "header", "format": "ew-recording", "version": 1, "created": ..., "scenario": ...,
     "source": "simulation", "tick_hz": 5.0}
    {"type": "frame", "t": <engine time>, "data": {EngineState}, "new_alerts": [Alert, ...]}
    ...
    {"type": "end", "frames": N, "duration_s": ...}

Replayed frames are re-labelled ``source="replay"`` and carry a :class:`ReplayStatus`, so a
console can never mistake them for live data. Files ending in ``.gz`` are gzip-compressed.
"""

from __future__ import annotations

import bisect
import gzip
import json
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from .models import DataSource, RecordingInfo, ReplayStatus

FORMAT = "ew-recording"
VERSION = 1
SUFFIXES = (".jsonl", ".jsonl.gz")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class RecordingError(ValueError):
    pass


def _open(path: Path, mode: str) -> IO[str]:
    if path.name.endswith(".gz"):
        return gzip.open(path, mode + "t", encoding="utf-8")  # type: ignore[return-value]
    return open(path, mode, encoding="utf-8")


def safe_name(name: str) -> str:
    """Validate a user-supplied recording name; returns it with a recording suffix."""
    if not name.endswith(SUFFIXES):
        name = name + ".jsonl.gz"
    if not _NAME_RE.match(name) or ".." in name:
        raise RecordingError("recording name may only contain letters, digits, '.', '_' and '-'")
    return name


def default_name(scenario: str, created: float | None = None) -> str:
    stamp = time.strftime(
        "%Y%m%dT%H%M%SZ", time.gmtime(created if created is not None else time.time())
    )
    return f"{scenario}-{stamp}.jsonl.gz"


# ------------------------------------------------------------------ writing


class Recorder:
    """Appends frames to a recording file. ``write`` takes JSON-ready dicts."""

    def __init__(
        self,
        path: Path,
        *,
        scenario: str,
        source: DataSource,
        tick_hz: float,
        created: float | None = None,
    ) -> None:
        self.path = path
        self.created = created if created is not None else time.time()
        self.scenario = scenario
        self.source = source
        self.frames = 0
        self.bytes = 0
        self.first_t: float | None = None
        self.last_t: float | None = None
        self._closed = False
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = _open(path, "w")
        self._emit(
            {
                "type": "header",
                "format": FORMAT,
                "version": VERSION,
                "created": self.created,
                "scenario": scenario,
                "source": source,
                "tick_hz": tick_hz,
            }
        )

    def _emit(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, separators=(",", ":")) + "\n"
        self._fh.write(line)
        self.bytes += len(line)

    def write(self, data: dict[str, Any], new_alerts: list[dict[str, Any]]) -> None:
        if self._closed:
            raise RecordingError("recorder is closed")
        t = float(data["time"])
        if self.first_t is None:
            self.first_t = t
        self.last_t = t
        self._emit({"type": "frame", "t": t, "data": data, "new_alerts": new_alerts})
        self.frames += 1

    @property
    def duration_s(self) -> float:
        if self.first_t is None or self.last_t is None:
            return 0.0
        return self.last_t - self.first_t

    def close(self) -> RecordingInfo:
        if not self._closed:
            self._emit({"type": "end", "frames": self.frames, "duration_s": self.duration_s})
            self._fh.close()
            self._closed = True
        return RecordingInfo(
            name=self.path.name,
            scenario=self.scenario,
            source=self.source,
            created=self.created,
            frames=self.frames,
            duration_s=self.duration_s,
            bytes=self.path.stat().st_size,
            complete=True,
        )


# ------------------------------------------------------------------ reading


def _records(path: Path) -> Iterator[dict[str, Any]]:
    with _open(path, "r") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def _check_header(header: dict[str, Any], path: Path) -> None:
    if header.get("type") != "header" or header.get("format") != FORMAT:
        raise RecordingError(f"{path.name} is not an EW recording")
    if header.get("version") != VERSION:
        raise RecordingError(f"{path.name}: unsupported recording version {header.get('version')}")


def recording_info(path: Path) -> RecordingInfo:
    """Summarise a recording without keeping its frames in memory."""
    it = _records(path)
    try:
        header = next(it)
    except StopIteration as exc:
        raise RecordingError(f"{path.name} is empty") from exc
    _check_header(header, path)
    frames = 0
    first_t = last_t = None
    complete = False
    for rec in it:
        if rec.get("type") == "frame":
            frames += 1
            t = float(rec["t"])
            first_t = t if first_t is None else first_t
            last_t = t
        elif rec.get("type") == "end":
            complete = True
    return RecordingInfo(
        name=path.name,
        scenario=header["scenario"],
        source=header["source"],
        created=float(header["created"]),
        frames=frames,
        duration_s=(last_t - first_t) if first_t is not None and last_t is not None else 0.0,
        bytes=path.stat().st_size,
        complete=complete,
    )


def list_recordings(directory: Path) -> list[RecordingInfo]:
    out: list[RecordingInfo] = []
    if not directory.is_dir():
        return out
    for p in sorted(directory.iterdir()):
        if p.is_file() and p.name.endswith(SUFFIXES):
            try:
                out.append(recording_info(p))
            except (RecordingError, json.JSONDecodeError, KeyError):
                continue
    out.sort(key=lambda r: r.created, reverse=True)
    return out


@dataclass
class Recording:
    """A whole recording loaded into memory, ready for the :class:`Player`."""

    path: Path
    header: dict[str, Any]
    frames: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> Recording:
        it = _records(path)
        try:
            header = next(it)
        except StopIteration as exc:
            raise RecordingError(f"{path.name} is empty") from exc
        _check_header(header, path)
        frames = [rec for rec in it if rec.get("type") == "frame"]
        if not frames:
            raise RecordingError(f"{path.name} has no frames")
        return cls(path=path, header=header, frames=frames)

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def t0(self) -> float:
        return float(self.frames[0]["t"])

    @property
    def duration_s(self) -> float:
        return float(self.frames[-1]["t"]) - self.t0

    def rel_times(self) -> list[float]:
        return [float(f["t"]) - self.t0 for f in self.frames]


class Player:
    """Walks a recording at a chosen speed. Call :meth:`advance` once per server tick."""

    def __init__(self, recording: Recording, *, speed: float = 1.0) -> None:
        self.recording = recording
        self._times = recording.rel_times()
        self.speed = speed
        self.position_s = 0.0
        self.playing = True
        self._index = -1  # last emitted frame

    # ----------------------------------------------------------- control
    def seek(self, position_s: float) -> None:
        self.position_s = min(max(0.0, position_s), self.recording.duration_s)
        # Emit the frame at the new position without re-firing its alerts.
        self._index = max(0, bisect.bisect_right(self._times, self.position_s) - 1)
        self._force = True

    _force = False

    def set_speed(self, speed: float) -> None:
        if speed <= 0:
            raise ValueError("speed must be positive")
        self.speed = speed

    def status(self) -> ReplayStatus:
        h = self.recording.header
        return ReplayStatus(
            name=self.recording.name,
            recorded_source=h["source"],
            recorded_at=float(h["created"]),
            scenario=h["scenario"],
            position_s=self.position_s,
            duration_s=self.recording.duration_s,
            speed=self.speed,
            playing=self.playing,
            frame=max(self._index, 0),
            frames=len(self.recording.frames),
        )

    # ------------------------------------------------------------- tick
    def advance(self, wall_dt: float) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Move the clock on and return (frame data, alerts new since the last call).

        The returned frame is labelled ``source="replay"`` and carries the replay status.
        Alerts from frames skipped at high speed are included; alerts are never re-fired
        after a seek. At the end of the recording playback pauses on the last frame.
        """
        if self.playing:
            self.position_s = min(self.position_s + wall_dt * self.speed, self.recording.duration_s)
            if self.position_s >= self.recording.duration_s:
                self.playing = False
        target = max(0, bisect.bisect_right(self._times, self.position_s) - 1)
        new_alerts: list[dict[str, Any]] = []
        if target > self._index:
            for i in range(self._index + 1, target + 1):
                new_alerts.extend(self.recording.frames[i]["new_alerts"])
            self._index = target
        self._force = False
        data = dict(self.recording.frames[self._index]["data"])
        data["source"] = "replay"
        data["replay"] = self.status().model_dump(mode="json")
        return data, new_alerts
