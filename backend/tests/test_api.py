import pytest
from fastapi.testclient import TestClient

from ew_core.api import create_app


@pytest.fixture
def client():
    with TestClient(create_app()) as c:
        yield c


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_node_identity(client):
    r = client.get("/api/node")
    assert r.status_code == 200
    body = r.json()
    assert body["node_id"] == "node-1"
    assert body["clock_source"] == "simulation"


def test_state_shape(client):
    r = client.get("/api/state")
    assert r.status_code == 200
    body = r.json()
    for key in ("time", "scenario", "node", "receiver", "ownship", "spectrum", "tracks", "alerts"):
        assert key in body


def test_library_and_scenarios(client):
    assert len(client.get("/api/library").json()) >= 17
    names = {s["name"] for s in client.get("/api/scenarios").json()}
    assert {"littoral_patrol", "quiet_range"} <= names


def test_receiver_update_and_validation(client):
    r = client.put("/api/receiver", json={"start_hz": 1e9, "stop_hz": 4e9})
    assert r.status_code == 200
    assert r.json()["start_hz"] == 1e9
    r = client.put("/api/receiver", json={"start_hz": 5e9, "stop_hz": 4e9})
    assert r.status_code == 422


def test_unknown_track_and_scenario(client):
    assert client.get("/api/tracks/E-999").status_code == 404
    assert client.post("/api/scenarios/nope/load").status_code == 404


def test_websocket_stream(client):
    with client.websocket_connect("/ws/stream") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello"
        state = ws.receive_json()
        assert state["type"] == "state"
        assert "spectrum" in state["data"]


def test_terrain_endpoints(client):
    info = client.get("/api/terrain").json()
    assert info["model"] in {"synthetic", "flat", "hgt"}
    r = client.get("/api/terrain/elevation", params={"lat": 55.48, "lon": -2.15})
    assert r.status_code == 200 and r.json()["elevation_m"] >= 0
    r = client.get(
        "/api/terrain/grid", params={"south": 55, "west": -2.5, "north": 56, "east": 0, "n": 20}
    )
    assert r.status_code == 200
    body = r.json()
    assert len(body["elevation_m"]) == body["n_lat"]
    r = client.get(
        "/api/terrain/grid", params={"south": 56, "west": -2.5, "north": 55, "east": 0, "n": 20}
    )
    assert r.status_code == 422


def test_coverage_endpoints(client):
    r = client.post(
        "/api/coverage",
        json={
            "lat": 55.35,
            "lon": -1.55,
            "eirp_dbm": 90,
            "freq_hz": 2.9e9,
            "n": 12,
            "radius_km": 20,
        },
    )
    assert r.status_code == 200
    assert len(r.json()["power_dbm"]) == 12
    assert client.get("/api/tracks/E-999/coverage").status_code == 404
    assert client.post("/api/coverage", json={"lat": 55, "lon": -1}).status_code == 422


def test_blue_network_and_links(client):
    net = client.get("/api/blue").json()
    assert {n["id"] for n in net["nodes"]} >= {"OWN", "GCS"}
    links = client.get("/api/links").json()
    assert isinstance(links, list)
    state = client.get("/api/state").json()
    assert "blue" in state and "links" in state
    # Replace the network with a minimal valid one, then reject an invalid one.
    minimal = {
        "nodes": [
            {"id": "OWN", "name": "own", "kind": "ownship"},
            {
                "id": "G",
                "name": "g",
                "kind": "ground",
                "position": {"lat": 55.4, "lon": -1.5, "alt_m": 10},
            },
        ],
        "links": [
            {
                "id": "L1",
                "name": "l1",
                "tx": "OWN",
                "rx": "G",
                "freq_hz": 1e9,
                "bandwidth_hz": 1e6,
                "tx_power_dbm": 40,
            }
        ],
    }
    r = client.put("/api/blue", json=minimal)
    assert r.status_code == 200 and r.json()["links"][0]["id"] == "L1"
    bad = {**minimal, "links": [{**minimal["links"][0], "rx": "NOPE"}]}
    assert client.put("/api/blue", json=bad).status_code == 422
    r = client.get("/api/links/L1/relay-grid", params={"n": 12, "radius_km": 20})
    assert r.status_code == 200
    body = r.json()
    assert len(body["margin_db"]) == 12 and body["link_id"] == "L1"
    assert client.get("/api/links/NOPE/relay-grid").status_code == 404


def test_library_import_export_schema(client):
    schema = client.get("/api/library/schema").json()
    assert "entries" in schema["properties"]
    r = client.get("/api/library/export")
    assert r.status_code == 200
    assert r.headers["content-disposition"].startswith("attachment")
    exported = r.json()
    assert exported["version"] == 1 and len(exported["entries"]) == 17

    new_entry = {
        "id": "UAS-VID-13",
        "name": "1.3 GHz analogue FPV video",
        "emitter_class": "uas_video",
        "threat": "medium",
        "freq_min_hz": 1.2e9,
        "freq_max_hz": 1.36e9,
        "pulsed": False,
        "bw_min_hz": 12e6,
        "bw_max_hz": 30e6,
    }
    r = client.post("/api/library/import", json={"library": [new_entry], "mode": "merge"})
    assert r.status_code == 200
    body = r.json()
    assert body["imported"] == 1 and body["total"] == 18 and body["ids"] == ["UAS-VID-13"]
    assert any(e["id"] == "UAS-VID-13" for e in client.get("/api/library").json())

    # Replace with the exported document (round trip) drops the merged entry again.
    r = client.post("/api/library/import", json={"library": exported, "mode": "replace"})
    assert r.status_code == 200 and r.json()["total"] == 17

    # Validation failures are reported, not applied.
    bad = {**new_entry, "freq_max_hz": 1e9}
    r = client.post("/api/library/import", json={"library": [bad], "mode": "merge"})
    assert r.status_code == 422 and "freq_min_hz" in r.json()["detail"]
    assert len(client.get("/api/library").json()) == 17


def test_library_env_file_loads_at_startup(tmp_path, monkeypatch):
    path = tmp_path / "lib.json"
    path.write_text(
        '{"version": 1, "entries": [{"id": "ONLY", "name": "only", "emitter_class": "voice_comms",'
        ' "threat": "low", "freq_min_hz": 1e8, "freq_max_hz": 2e8, "pulsed": false}]}'
    )
    monkeypatch.setenv("EW_LIBRARY", str(path))
    with TestClient(create_app()) as c:
        assert [e["id"] for e in c.get("/api/library").json()] == ["ONLY"]


@pytest.fixture
def rec_client(tmp_path, monkeypatch):
    monkeypatch.setenv("EW_RECORDINGS_DIR", str(tmp_path))
    monkeypatch.setenv("EW_SEED", "7")
    with TestClient(create_app()) as c:
        yield c


def test_state_is_labelled_simulation(client):
    body = client.get("/api/state").json()
    assert body["source"] == "simulation" and body["replay"] is None


def test_record_then_replay(rec_client, tmp_path):
    c = rec_client
    assert c.get("/api/recording").json() == {
        "recording": False,
        "name": None,
        "frames": 0,
        "bytes": 0,
        "started": None,
    }
    assert c.get("/api/recordings").json() == []
    r = c.post("/api/recording/start", json={"name": "demo"})
    assert r.status_code == 200 and r.json()["recording"] is True
    assert r.json()["name"] == "demo.jsonl.gz"
    assert c.post("/api/recording/start").status_code == 409
    assert c.post("/api/replay/start", json={"name": "demo"}).status_code == 409
    # Let the server loop write a few frames.
    with c.websocket_connect("/ws/stream") as ws:
        ws.receive_json()
        for _ in range(4):
            frame = ws.receive_json()
            assert frame["data"]["source"] == "simulation"
    r = c.post("/api/recording/stop")
    assert r.status_code == 200
    info = r.json()
    assert info["name"] == "demo.jsonl.gz" and info["frames"] >= 3 and info["complete"]
    assert c.post("/api/recording/stop").status_code == 409
    assert [i["name"] for i in c.get("/api/recordings").json()] == ["demo.jsonl.gz"]

    assert c.get("/api/replay").json() is None
    assert c.post("/api/replay/start", json={"name": "nope"}).status_code == 404
    assert c.post("/api/replay/start", json={"name": "../etc"}).status_code == 422
    r = c.post("/api/replay/start", json={"name": "demo", "speed": 2.0})
    assert r.status_code == 200
    st = r.json()
    assert st["name"] == "demo.jsonl.gz" and st["speed"] == 2.0 and st["playing"]
    assert st["recorded_source"] == "simulation" and st["frames"] == info["frames"]

    # Everything the console sees in replay is labelled and the live picture is frozen.
    body = c.get("/api/state").json()
    assert body["source"] == "replay" and body["replay"]["name"] == "demo.jsonl.gz"
    with c.websocket_connect("/ws/stream") as ws:
        ws.receive_json()
        first = ws.receive_json()
        assert first["data"]["source"] == "replay"
        nxt = ws.receive_json()
        assert nxt["data"]["source"] == "replay"
    assert c.put("/api/receiver", json={"start_hz": 1e9}).status_code == 409
    assert c.post("/api/scenarios/quiet_range/load").status_code == 409
    assert c.post("/api/recording/start").status_code == 409

    r = c.post("/api/replay/control", json={"playing": False, "seek_s": 0.0, "speed": 1.0})
    assert r.status_code == 200
    assert r.json()["playing"] is False and r.json()["position_s"] == 0.0
    assert c.post("/api/replay/control", json={"speed": 0}).status_code == 422

    r = c.post("/api/replay/stop")
    assert r.status_code == 200 and r.json()["source"] == "simulation"
    assert c.post("/api/replay/stop").status_code == 409
    assert c.get("/api/state").json()["source"] == "simulation"
    assert c.post("/api/replay/control", json={"playing": True}).status_code == 409


def test_kmz_export(client):
    r = client.get("/api/export/kmz")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/vnd.google-earth.kmz")
    assert "simulation.kmz" in r.headers["content-disposition"]
    assert r.content[:2] == b"PK"
    assert client.get("/api/export/kmz", params={"coverage_track": "E-999"}).status_code == 404
