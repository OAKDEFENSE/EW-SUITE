import json

import pytest

from ew_core.engine import Engine
from ew_core.record import record
from ew_core.recorder import (
    Player,
    Recorder,
    Recording,
    RecordingError,
    default_name,
    list_recordings,
    recording_info,
    safe_name,
)


def _frames(engine: Engine, n: int, dt: float = 0.2):
    for _ in range(n):
        alerts = engine.tick(dt)
        yield engine.state().model_dump(mode="json"), [a.model_dump(mode="json") for a in alerts]


@pytest.mark.parametrize("suffix", [".jsonl", ".jsonl.gz"])
def test_round_trip(tmp_path, suffix):
    engine = Engine("quiet_range", seed=3, start_time=1000.0)
    rec = Recorder(tmp_path / f"r{suffix}", scenario="quiet_range", source="simulation", tick_hz=5)
    for data, alerts in _frames(engine, 10):
        rec.write(data, alerts)
    info = rec.close()
    assert info.frames == 10 and info.complete and info.source == "simulation"
    assert info.duration_s == pytest.approx(9 * 0.2)

    loaded = Recording.load(tmp_path / f"r{suffix}")
    assert len(loaded.frames) == 10
    assert loaded.header["scenario"] == "quiet_range"
    assert loaded.frames[0]["data"]["source"] == "simulation"
    assert recording_info(tmp_path / f"r{suffix}").model_dump() == info.model_dump()


def test_player_labels_frames_and_carries_alerts(tmp_path):
    rec = record(
        scenario="littoral_patrol", duration_s=4.0, out=tmp_path / "a.jsonl", seed=1, start_time=0.0
    )
    assert rec.frames == 20
    player = Player(Recording.load(tmp_path / "a.jsonl"))
    data, alerts = player.advance(0.0)
    assert data["source"] == "replay"
    assert data["replay"]["frame"] == 0 and data["replay"]["playing"] is True
    # Every alert in the recording comes out exactly once at 1x.
    seen = [a["id"] for a in alerts]
    for _ in range(40):
        _, more = player.advance(0.2)
        seen.extend(a["id"] for a in more)
    expected = [a["id"] for f in player.recording.frames for a in f["new_alerts"]]
    assert seen == expected
    status = player.status()
    assert status.playing is False and status.position_s == pytest.approx(status.duration_s)
    assert status.frame == 19


def test_player_speed_pause_and_seek(tmp_path):
    record(scenario="quiet_range", duration_s=4.0, out=tmp_path / "q.jsonl", seed=1, start_time=0.0)
    player = Player(Recording.load(tmp_path / "q.jsonl"), speed=4.0)
    player.advance(0.2)  # 0.8 s of recording -> frame index 4
    assert player.status().frame == 4
    player.playing = False
    player.advance(1.0)
    assert player.status().frame == 4
    player.seek(2.0)
    data, alerts = player.advance(0.0)
    assert alerts == [] and data["replay"]["position_s"] == pytest.approx(2.0)
    assert data["replay"]["frame"] == 10
    player.seek(99.0)
    assert player.status().position_s == pytest.approx(player.recording.duration_s)
    with pytest.raises(ValueError):
        player.set_speed(0)


def test_names_and_listing(tmp_path):
    assert safe_name("demo") == "demo.jsonl.gz"
    assert safe_name("demo.jsonl") == "demo.jsonl"
    for bad in ("../x", "a/b", ".hidden", "sp ace"):
        with pytest.raises(RecordingError):
            safe_name(bad)
    assert default_name("littoral_patrol", 0.0) == "littoral_patrol-19700101T000000Z.jsonl.gz"

    record(scenario="quiet_range", duration_s=1.0, out=tmp_path / "one.jsonl.gz", start_time=0.0)
    (tmp_path / "junk.jsonl").write_text("not json\n")
    (tmp_path / "other.txt").write_text("{}")
    # A recording cut off without an end marker still lists, flagged incomplete.
    lines = tmp_path / "one.jsonl.gz"
    partial = tmp_path / "partial.jsonl"
    full = Recording.load(lines)
    with open(partial, "w") as fh:
        fh.write(json.dumps(full.header) + "\n")
        fh.write(json.dumps(full.frames[0]) + "\n")
    infos = {i.name: i for i in list_recordings(tmp_path)}
    assert set(infos) == {"one.jsonl.gz", "partial.jsonl"}
    assert infos["one.jsonl.gz"].complete and infos["partial.jsonl"].complete is False
    assert infos["partial.jsonl"].frames == 1
    assert list_recordings(tmp_path / "missing") == []


def test_rejects_foreign_files(tmp_path):
    p = tmp_path / "x.jsonl"
    p.write_text(json.dumps({"type": "header", "format": "other", "version": 1}) + "\n")
    with pytest.raises(RecordingError):
        Recording.load(p)
    p.write_text("")
    with pytest.raises(RecordingError):
        recording_info(p)
