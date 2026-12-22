import json

from ew_core.evaluate import format_report, main, run_batch, run_trial, summarise
from ew_core.models import EmitterClass


def test_trial_scores_quiet_range():
    t = run_trial("quiet_range", duration_s=40.0, seed=1)
    by_id = {r.emitter_id: r for r in t.emitters}
    assert set(by_id) == {"SIM-ASR", "SIM-NAV"}
    asr = by_id["SIM-ASR"]
    assert asr.detected and asr.track_id is not None
    assert asr.detect_latency_s is not None and 0 < asr.detect_latency_s < 10
    assert asr.truth_class == EmitterClass.SURVEILLANCE_RADAR
    assert asr.classified_as == EmitterClass.SURVEILLANCE_RADAR and asr.class_correct is True
    assert asr.truth_range_m > 1000
    assert t.false_tracks == []
    assert t.tracks_total >= 1


def test_trial_tracks_fix_error_against_truth():
    # Long enough for the bearings-only solver to converge on the surveillance radar.
    t = run_trial("quiet_range", duration_s=150.0, seed=2)
    asr = next(r for r in t.emitters if r.emitter_id == "SIM-ASR")
    assert asr.geolocated and asr.fix_latency_s is not None
    assert asr.fix_error_m is not None and asr.reported_radius_m is not None
    assert asr.within_radius == (asr.fix_error_m <= asr.reported_radius_m)
    assert asr.first_fix_error_m is not None


def test_jitter_moves_emitters_and_seeds_differ():
    a = run_trial("quiet_range", duration_s=5.0, seed=1, placement_jitter_m=3000.0)
    b = run_trial("quiet_range", duration_s=5.0, seed=2, placement_jitter_m=3000.0)
    c = run_trial("quiet_range", duration_s=5.0, seed=1, placement_jitter_m=0.0)
    ra = {r.emitter_id: r.truth_range_m for r in a.emitters}
    rb = {r.emitter_id: r.truth_range_m for r in b.emitters}
    rc = {r.emitter_id: r.truth_range_m for r in c.emitters}
    assert ra != rc and ra != rb
    for k in ra:
        assert abs(ra[k] - rc[k]) <= 3000.0 + 1.0


def test_batch_summary_and_report(tmp_path):
    res = run_batch("quiet_range", trials=2, duration_s=30.0, seed=5)
    s = res.summary
    assert s.source == "simulation" and s.trials == 2 and s.emitters_per_trial == 2
    assert 0.0 <= s.detection_rate <= 1.0
    assert len(s.per_emitter) == 2 and all(e.trials == 2 for e in s.per_emitter)
    assert [t.seed for t in res.trials] == [5, 6]
    report = format_report(res)
    assert report.startswith("SIMULATION RESULTS")
    assert "Not a measurement" in report and "SIM-ASR" in report
    # Round trip through JSON keeps the label.
    dumped = json.loads(res.model_dump_json())
    assert dumped["summary"]["source"] == "simulation"
    assert summarise([], scenario="x", tick_hz=5, terrain="flat", placement_jitter_m=0).trials == 0


def test_cli_writes_json_and_csv(tmp_path, capsys):
    out_json, out_csv = tmp_path / "r.json", tmp_path / "r.csv"
    rc = main(
        [
            "--scenario",
            "quiet_range",
            "--trials",
            "1",
            "--duration",
            "10",
            "--json",
            str(out_json),
            "--csv",
            str(out_csv),
        ]
    )
    assert rc == 0
    assert "SIMULATION RESULTS" in capsys.readouterr().out
    data = json.loads(out_json.read_text())
    assert data["summary"]["scenario"] == "quiet_range"
    lines = out_csv.read_text().splitlines()
    assert lines[0].startswith("source,scenario,seed,emitter_id")
    assert len(lines) == 3 and lines[1].startswith("simulation,quiet_range,1,")
