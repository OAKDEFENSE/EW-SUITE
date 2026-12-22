import json

import pytest

from ew_core.library import (
    DEFAULT_LIBRARY,
    LibraryError,
    dump_library,
    library_schema,
    load_library_file,
    load_library_text,
    merge_library,
    parse_library,
    validate_library,
)
from ew_core.models import EmitterClass, SignalLibraryEntry, ThreatLevel


def _entry(**kw):
    base = dict(
        id="T-1",
        name="test",
        emitter_class=EmitterClass.VOICE_COMMS,
        threat=ThreatLevel.LOW,
        freq_min_hz=100e6,
        freq_max_hz=200e6,
        pulsed=False,
    )
    base.update(kw)
    return SignalLibraryEntry(**base)


def test_default_library_comes_from_json_and_is_valid():
    assert len(DEFAULT_LIBRARY) == 17
    assert {e.id for e in DEFAULT_LIBRARY} >= {"FC-X", "JAM-WB", "UAS-C2-24", "UAS-VID-58"}
    validate_library(DEFAULT_LIBRARY)


def test_dump_and_load_roundtrip(tmp_path):
    text = dump_library(DEFAULT_LIBRARY)
    doc = json.loads(text)
    assert doc["version"] == 1 and len(doc["entries"]) == 17
    assert "pri_min_us" not in doc["entries"][0]  # CW entry: None fields omitted
    path = tmp_path / "lib.json"
    path.write_text(text)
    assert load_library_file(path) == DEFAULT_LIBRARY


def test_bare_list_and_container_both_parse():
    entries = [_entry().model_dump(exclude_none=True)]
    assert parse_library(entries)[0].id == "T-1"
    assert parse_library({"version": 1, "entries": entries})[0].id == "T-1"


@pytest.mark.parametrize(
    "bad, message",
    [
        ({"id": "T-2"}, "duplicate id"),
        ({"freq_min_hz": 300e6}, "freq_min_hz"),
        ({"pri_min_us": 10.0}, "given together"),
        ({"pulsed": True, "pri_min_us": 50.0, "pri_max_us": 10.0}, "pri_min_us > pri_max_us"),
        ({"pri_min_us": 10.0, "pri_max_us": 20.0}, "continuous-wave"),
        ({"bw_min_hz": 5e6, "bw_max_hz": 1e6}, "bw_min_hz > bw_max_hz"),
        ({"bw_max_hz": 0.0}, "positive"),
    ],
)
def test_validation_rules(bad, message):
    entries = [_entry(id="T-2"), _entry(**bad)]
    with pytest.raises(LibraryError, match=message):
        validate_library(entries)


def test_bad_json_and_bad_shape():
    with pytest.raises(LibraryError, match="invalid JSON"):
        load_library_text("{not json")
    with pytest.raises(LibraryError):
        parse_library({"version": 1, "entries": [{"id": "X"}]})  # missing required fields
    with pytest.raises(LibraryError):
        parse_library({"version": 99, "entries": []})


def test_merge_overrides_by_id_and_appends():
    current = [_entry(id="A", name="old A"), _entry(id="B")]
    incoming = [_entry(id="A", name="new A"), _entry(id="C")]
    merged = merge_library(current, incoming, "merge")
    assert [e.id for e in merged] == ["A", "B", "C"]
    assert merged[0].name == "new A"
    replaced = merge_library(current, incoming, "replace")
    assert [e.id for e in replaced] == ["A", "C"]


def test_schema_describes_entries():
    schema = library_schema()
    assert "entries" in schema["properties"]
    entry = schema["$defs"]["SignalLibraryEntry"]
    assert {"id", "name", "emitter_class", "threat", "freq_min_hz", "freq_max_hz", "pulsed"} <= set(
        entry["required"]
    )
