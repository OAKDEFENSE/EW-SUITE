from ew_core.engine import Engine
from ew_core.eventlog import read_events
from ew_core.models import ClockSource


def test_state_reports_node_identity_and_clock():
    eng = Engine("quiet_range", seed=1, start_time=0.0, node_id="sandbox-n2")
    state = eng.state()
    assert state.node.node_id == "sandbox-n2"
    assert state.node.clock_source == ClockSource.SIMULATION
    assert state.node.clock_uncertainty_s is None
    assert all(a.node_id == "sandbox-n2" for a in state.alerts)


def test_tracks_name_contributing_node():
    eng = Engine("littoral_patrol", seed=3, start_time=0.0, node_id="n7")
    for _ in range(25):
        eng.tick(0.2)
    assert eng.tracks
    assert all(t.node_ids == ["n7"] for t in eng.tracks)


def test_event_log_records_alerts_with_track_snapshots(tmp_path):
    path = tmp_path / "logs" / "events.jsonl"
    eng = Engine("littoral_patrol", seed=3, start_time=0.0, node_id="n1", event_log=str(path))
    for _ in range(25):
        eng.tick(0.2)
    eng.close()

    events = read_events(path)
    assert events[0]["kind"] == "session_start"
    assert events[0]["data"]["node_id"] == "n1"
    alerts = [e for e in events if e["kind"] == "alert"]
    assert len(alerts) == eng._alert_seq
    assert all(e["node_id"] == "n1" and e["clock_source"] == "simulation" for e in events)
    with_track = [e for e in alerts if e["data"]["track_id"] is not None]
    assert with_track, "expected at least one new-track alert in 5 s of littoral_patrol"
    for e in with_track:
        assert e["data"]["track"]["id"] == e["data"]["track_id"]
        assert e["data"]["track"]["node_ids"] == ["n1"]


def test_event_log_appends_across_sessions(tmp_path):
    path = tmp_path / "events.jsonl"
    for _ in range(2):
        Engine("quiet_range", seed=1, start_time=0.0, event_log=str(path)).close()
    kinds = [e["kind"] for e in read_events(path)]
    assert kinds.count("session_start") == 2
