"""Signal library: loading, validation, import and export.

The shipped library is the JSON file ``ew_core/data/default_library.json``. Every entry
there is generic, textbook-level and unclassified: parameter ranges describe broad
equipment categories, not specific systems. Operators load their own sets with
``EW_LIBRARY=/path/to/library.json`` at startup or through ``POST /api/library/import``.

File format (``version`` 1)::

    {"version": 1, "entries": [ {SignalLibraryEntry}, ... ]}

A bare JSON array of entries is accepted too. See ``library_schema()`` for the entry schema.
"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from .models import SignalLibraryEntry

MHZ = 1e6
GHZ = 1e9
LIBRARY_FORMAT_VERSION = 1


class LibraryDocument(BaseModel):
    """On-disk / on-the-wire container for a library."""

    version: int = Field(default=LIBRARY_FORMAT_VERSION, ge=1, le=LIBRARY_FORMAT_VERSION)
    entries: list[SignalLibraryEntry]


class LibraryError(ValueError):
    """Raised for a library that parses but fails the consistency rules."""


def validate_library(entries: list[SignalLibraryEntry]) -> list[SignalLibraryEntry]:
    """Apply the consistency rules a schema cannot express. Returns the entries unchanged."""
    seen: set[str] = set()
    problems: list[str] = []
    for e in entries:
        if not e.id.strip():
            problems.append("an entry has an empty id")
        if e.id in seen:
            problems.append(f"duplicate id {e.id!r}")
        seen.add(e.id)
        if e.freq_min_hz <= 0 or e.freq_max_hz <= e.freq_min_hz:
            problems.append(f"{e.id}: freq_min_hz must be > 0 and < freq_max_hz")
        if (e.pri_min_us is None) != (e.pri_max_us is None):
            problems.append(f"{e.id}: pri_min_us and pri_max_us must be given together")
        if (e.pw_min_us is None) != (e.pw_max_us is None):
            problems.append(f"{e.id}: pw_min_us and pw_max_us must be given together")
        if e.pri_min_us is not None and e.pri_max_us is not None and e.pri_min_us > e.pri_max_us:
            problems.append(f"{e.id}: pri_min_us > pri_max_us")
        if e.pw_min_us is not None and e.pw_max_us is not None and e.pw_min_us > e.pw_max_us:
            problems.append(f"{e.id}: pw_min_us > pw_max_us")
        if not e.pulsed and (e.pri_min_us is not None or e.pw_min_us is not None):
            problems.append(f"{e.id}: pulse ranges given for a continuous-wave entry")
        if e.bw_min_hz is not None and e.bw_max_hz is not None and e.bw_min_hz > e.bw_max_hz:
            problems.append(f"{e.id}: bw_min_hz > bw_max_hz")
        if (e.bw_min_hz is not None and e.bw_min_hz < 0) or (
            e.bw_max_hz is not None and e.bw_max_hz <= 0
        ):
            problems.append(f"{e.id}: bandwidth limits must be positive")
    if problems:
        raise LibraryError("; ".join(problems))
    return entries


def parse_library(data: Any) -> list[SignalLibraryEntry]:
    """Parse a decoded JSON document (container object or bare list) into validated entries."""
    try:
        if isinstance(data, list):
            doc = LibraryDocument(entries=data)
        else:
            doc = LibraryDocument.model_validate(data)
    except ValidationError as exc:
        raise LibraryError(str(exc)) from exc
    return validate_library(doc.entries)


def load_library_text(text: str) -> list[SignalLibraryEntry]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LibraryError(f"invalid JSON: {exc}") from exc
    return parse_library(data)


def load_library_file(path: str | Path) -> list[SignalLibraryEntry]:
    return load_library_text(Path(path).read_text(encoding="utf-8"))


def dump_library(entries: list[SignalLibraryEntry]) -> str:
    doc = LibraryDocument(entries=entries)
    return json.dumps(doc.model_dump(exclude_none=True), indent=2) + "\n"


def library_schema() -> dict[str, Any]:
    """JSON Schema for the library document, for tooling and for the API."""
    return LibraryDocument.model_json_schema()


def merge_library(
    current: list[SignalLibraryEntry],
    incoming: list[SignalLibraryEntry],
    mode: Literal["replace", "merge"],
) -> list[SignalLibraryEntry]:
    """``replace`` discards the current set; ``merge`` overrides matching ids and appends."""
    if mode == "replace":
        return validate_library(list(incoming))
    by_id = {e.id: e for e in current}
    order = [e.id for e in current]
    for e in incoming:
        if e.id not in by_id:
            order.append(e.id)
        by_id[e.id] = e
    return validate_library([by_id[i] for i in order])


def _load_default() -> list[SignalLibraryEntry]:
    text = resources.files("ew_core.data").joinpath("default_library.json").read_text("utf-8")
    return load_library_text(text)


DEFAULT_LIBRARY: list[SignalLibraryEntry] = _load_default()


def get_entry(library: list[SignalLibraryEntry], entry_id: str) -> SignalLibraryEntry | None:
    return next((e for e in library if e.id == entry_id), None)
