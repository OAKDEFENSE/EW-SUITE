"""Append-only JSON Lines record of what the node reported.

Each line is one self-contained JSON object, so a log can be tailed, grepped, or loaded
with any JSON Lines reader. Records carry the node identity and clock quality they were
produced under, so logs from several nodes can be merged and their timing trusted only as
far as the clock allows.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import IO, Any

from .models import Alert, EmitterTrack, NodeInfo

SCHEMA_VERSION = 1


class EventLog:
    """Writes alert records (with the track snapshot that caused them) to a JSONL file."""

    def __init__(self, path: str | Path, node: NodeInfo) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.node = node
        self._fh: IO[str] | None = self.path.open("a", encoding="utf-8")
        self.write("session_start", self.node.model_dump(mode="json"))

    def write(self, kind: str, data: dict[str, Any], time: float | None = None) -> None:
        if self._fh is None:
            return
        record = {
            "v": SCHEMA_VERSION,
            "kind": kind,
            "time": time,
            "node_id": self.node.node_id,
            "clock_source": self.node.clock_source.value,
            "clock_uncertainty_s": self.node.clock_uncertainty_s,
            "data": data,
        }
        self._fh.write(json.dumps(record, separators=(",", ":")) + "\n")
        self._fh.flush()

    def alert(self, alert: Alert, track: EmitterTrack | None) -> None:
        data = alert.model_dump(mode="json")
        data["track"] = track.model_dump(mode="json") if track is not None else None
        self.write("alert", data, time=alert.time)

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


def read_events(path: str | Path) -> list[dict[str, Any]]:
    """Load every record from a log written by :class:`EventLog`."""
    with Path(path).open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]
