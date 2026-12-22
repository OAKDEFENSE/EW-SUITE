import json

import pytest
from fastapi.testclient import TestClient

from ew_core.api import create_app
from ew_core.engine import Engine
from ew_core.scenarios import (
    ScenarioError,
    dump_scenario,
    load_scenario_dir,
    load_scenario_file,
    parse_scenario,
    scenario_from_doc,
    scenario_schema,
    scenario_to_doc,
)
from ew_core.simulation import build_scenarios


def test_builtin_scenarios_round_trip():
    for name, sc in build_scenarios().items():
        doc = scenario_to_doc(sc)
        again = scenario_to_doc(scenario_from_doc(parse_scenario(json.loads(dump_scenario(doc)))))
        assert again.model_dump() == doc.model_dump()
        rebuilt = scenario_from_doc(doc)
        assert rebuilt.name == name and len(rebuilt.emitters) == len(sc.emitters)
        assert rebuilt.route.speed_mps == pytest.approx(sc.route.speed_mps)
        assert rebuilt.blue_network.model_dump() == sc.blue_network.model_dump()


def test_validation_messages_name_the_field():
    base = scenario_to_doc(build_scenarios()["quiet_range"]).model_dump(mode="json")
    bad = json.loads(json.dumps(base))
    bad["emitters"][0]["pw_us"] = 5000.0  # longer than the PRI
    with pytest.raises(ScenarioError, match="pulse width"):
        parse_scenario(bad)
    bad = json.loads(json.dumps(base))
    bad["emitters"].append(dict(bad["emitters"][0]))
    with pytest.raises(ScenarioError, match="duplicate emitter ids"):
        parse_scenario(bad)
    bad = json.loads(json.dumps(base))
    bad["route"]["waypoints"] = [[55.0, -1.0]]
    with pytest.raises(ScenarioError, match="route.waypoints"):
        parse_scenario(bad)
    bad = json.loads(json.dumps(base))
    bad["name"] = "Bad Name"
    with pytest.raises(ScenarioError, match="name"):
        parse_scenario(bad)
    with pytest.raises(ScenarioError):
        parse_scenario({"format": "other"})
    schema = scenario_schema()
    assert schema["title"] == "EW Suite scenario" and "emitters" in schema["properties"]


def test_files_and_directory(tmp_path):
    doc = scenario_to_doc(build_scenarios()["quiet_range"])
    (tmp_path / "a.json").write_text(dump_scenario(doc))
    (tmp_path / "notes.txt").write_text("ignored")
    assert load_scenario_file(tmp_path / "a.json").name == "quiet_range"
    assert [d.name for d in load_scenario_dir(tmp_path)] == ["quiet_range"]
    assert load_scenario_dir(tmp_path / "missing") == []
    (tmp_path / "b.json").write_text("{not json")
    with pytest.raises(ScenarioError, match="b.json"):
        load_scenario_dir(tmp_path)


def test_shipped_example_loads():
    from pathlib import Path

    doc = load_scenario_file(
        Path(__file__).resolve().parents[1] / "scenarios" / "example-scenario.json"
    )
    assert doc.name == "example_harbour" and len(doc.emitters) == 2


def test_engine_add_and_reload_resets_geometry():
    eng = Engine("quiet_range", seed=1, start_time=0.0)
    doc = scenario_to_doc(build_scenarios()["quiet_range"])
    doc.name, doc.title = "custom", "Custom"
    doc.emitters[0].lat += 0.5
    info = eng.add_scenario(doc)
    assert info.name == "custom" and "custom" in {s.name for s in eng.list_scenarios()}
    eng.load_scenario("custom")
    assert eng.env.scenario.emitters[0].lat == pytest.approx(doc.emitters[0].lat)
    for _ in range(20):
        eng.tick(1.0)
    moved = eng.env.scenario.route._progress_m
    assert moved > 0
    eng.load_scenario("custom")
    assert eng.env.scenario.route._progress_m == 0.0
    # Replacing an import by name updates the catalogue entry.
    doc.title = "Custom v2"
    assert eng.add_scenario(doc).title == "Custom v2"


def test_api_import_export_and_schema(tmp_path, monkeypatch):
    doc = scenario_to_doc(build_scenarios()["quiet_range"])
    doc.name, doc.title = "from_dir", "From directory"
    (tmp_path / "s.json").write_text(dump_scenario(doc))
    monkeypatch.setenv("EW_SCENARIOS_DIR", str(tmp_path))
    with TestClient(create_app()) as c:
        names = {s["name"] for s in c.get("/api/scenarios").json()}
        assert "from_dir" in names
        assert c.get("/api/scenarios/schema").json()["title"] == "EW Suite scenario"
        body = {"scenario": {**doc.model_dump(mode="json"), "name": "posted", "title": "Posted"}}
        r = c.post("/api/scenarios/import", json=body)
        assert r.status_code == 200 and r.json()["name"] == "posted"
        assert c.get("/api/state").json()["scenario"] == "posted"
        r = c.post("/api/scenarios/import", json={"scenario": {"name": "x"}, "load": False})
        assert r.status_code == 422 and "route" in r.json()["detail"]
        r = c.get("/api/scenarios/posted/export")
        assert r.status_code == 200
        assert json.loads(r.content)["name"] == "posted"
        assert c.get("/api/scenarios/nope/export").status_code == 404
        # Built-ins export too and come back unchanged.
        exported = json.loads(c.get("/api/scenarios/littoral_patrol/export").content)
        assert parse_scenario(exported).name == "littoral_patrol"
