import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ew_core.api import create_app
from ew_core.auth import AuthConfig, Role


def test_open_when_no_tokens():
    with TestClient(create_app(AuthConfig(None, None))) as client:
        h = client.get("/api/health").json()
        assert h["auth"] is False and h["role"] == "operator"
        assert client.get("/api/tracks").status_code == 200
        assert client.put("/api/receiver", json={"n_bins": 512}).status_code == 200


def test_roles_enforced():
    cfg = AuthConfig("op-secret", "view-secret")
    with TestClient(create_app(cfg)) as c:
        assert c.get("/api/health").json()["auth"] is True
        assert c.get("/api/health").json()["role"] is None
        assert c.get("/api/tracks").status_code == 401
        assert c.get("/api/tracks").headers["www-authenticate"] == "Bearer"
        assert c.get("/api/tracks", headers={"Authorization": "Bearer wrong"}).status_code == 401
        view = {"Authorization": "Bearer view-secret"}
        op = {"Authorization": "Bearer op-secret"}
        assert c.get("/api/health", headers=view).json()["role"] == "viewer"
        assert c.get("/api/tracks", headers=view).status_code == 200
        assert c.get("/api/export/kmz", headers=view).status_code == 200
        assert c.put("/api/receiver", json={"n_bins": 512}, headers=view).status_code == 403
        assert c.post("/api/recording/start", headers=view).status_code == 403
        assert c.post("/api/scenarios/quiet_range/load", headers=view).status_code == 403
        assert c.put("/api/receiver", json={"n_bins": 512}, headers=op).status_code == 200
        assert c.post("/api/scenarios/quiet_range/load", headers=op).status_code == 200
        # WebSocket: token in the query string; a viewer's retune is ignored.
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/ws/stream"):
                pass
        with c.websocket_connect("/ws/stream?token=view-secret") as ws:
            assert ws.receive_json()["type"] == "hello"
            ws.receive_json()
            ws.send_json({"type": "retune", "data": {"n_bins": 256}})
            ws.receive_json()
        assert c.get("/api/receiver", headers=op).json()["n_bins"] == 512
        with c.websocket_connect("/ws/stream?token=op-secret") as ws:
            ws.receive_json()
            ws.receive_json()
            ws.send_json({"type": "retune", "data": {"n_bins": 256}})
            ws.receive_json()
        assert c.get("/api/receiver", headers=op).json()["n_bins"] == 256


def test_viewer_only_and_bad_config(monkeypatch):
    with TestClient(create_app(AuthConfig(None, "view-secret"))) as c:
        assert (
            c.get("/api/tracks", headers={"Authorization": "Bearer view-secret"}).status_code == 200
        )
        assert (
            c.put(
                "/api/receiver",
                json={"n_bins": 512},
                headers={"Authorization": "Bearer view-secret"},
            ).status_code
            == 403
        )
    with pytest.raises(ValueError):
        AuthConfig("same", "same")
    monkeypatch.setenv("EW_OPERATOR_TOKEN", "env-op")
    with TestClient(create_app()) as c:
        assert c.get("/api/tracks").status_code == 401
        assert c.get("/api/tracks", headers={"Authorization": "Bearer env-op"}).status_code == 200
    assert AuthConfig(None, None).role_for("anything") == Role.OPERATOR
