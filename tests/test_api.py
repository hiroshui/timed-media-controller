from fastapi.testclient import TestClient
import pytest

from timed_media.app import create_app
from timed_media.controller import Controller, State
from timed_media.media import MockMediaBackend

CONTROL = {"X-Timed-Media-Control": "1"}


def setup(host="127.0.0.1:8765", token=None, peer="127.0.0.1"):
    controller = Controller(MockMediaBackend())
    app = create_app(controller, {host}, token, mock=True)
    return controller, TestClient(app, base_url=f"http://{host}", client=(peer, 50000))


def test_local_dashboard_refresh_and_shutdown():
    controller, client = setup()
    with client:
        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        started = client.post("/api/session/start", json={"duration": 20}, headers=CONTROL)
        assert started.status_code == 200
        assert started.json()["state"] == "playing"
        assert client.get("/").status_code == 200
        refreshed = client.get("/api/status").json()
        assert refreshed["song_number"] == 1 and refreshed["state"] == "playing"
        assert 0 < refreshed["playback_remaining"] <= started.json()["playback_remaining"]
        assert client.post("/api/bingo", headers=CONTROL).json()["pause_reason"] == "bingo"
        assert client.post("/api/session/resume", headers=CONTROL).json()["state"] == "playing"
    assert controller.state == State.STOPPED
    assert controller.media.state == "paused"


@pytest.mark.parametrize("invalid", [
    {"duration": 0}, {"duration": 1.5}, {"gap": 301}, {"offset": -1},
    {"duration": "30"}, {"start_mode": "random"}, {"command": "any"},
])
def test_invalid_config(invalid):
    _, client = setup()
    with client:
        assert client.put("/api/config", json=invalid, headers=CONTROL).status_code == 422


def test_history_and_state_conflicts():
    _, client = setup()
    with client:
        assert client.post("/api/session/start", headers=CONTROL).status_code == 200
        assert client.post("/api/session/start", headers=CONTROL).status_code == 409
        assert client.post("/api/history/clear", headers=CONTROL).status_code == 409
        assert client.post("/api/session/stop", headers=CONTROL).status_code == 200
        entry, = client.get("/api/history").json()
        assert entry["track"]["id"] == "mock:1" and entry["outcome"] == "stopped"
        assert client.post("/api/history/clear", headers=CONTROL).status_code == 204
        assert client.get("/api/history").json() == []


def test_lan_auth_host_origin_and_csrf():
    host = "192.168.1.10:8765"
    _, client = setup(host, token="test-secret", peer="192.168.1.11")
    auth = {"Authorization": "Bearer test-secret"}
    with client:
        assert client.get("/").status_code == 200
        for path in ("/api/status", "/api/config", "/api/history"):
            assert client.get(path).status_code == 401
        assert client.post("/api/session/start", headers=CONTROL).status_code == 401
        assert client.post("/api/session/start", headers=auth).status_code == 403
        authenticated = auth | CONTROL
        assert client.get("/api/status", headers=auth).status_code == 200
        assert client.get("/api/status", headers=auth | {"Host": "attacker.invalid"}).status_code == 403
        assert client.post(
            "/api/session/start", headers=authenticated | {"Origin": "http://attacker.invalid"}
        ).status_code == 403
        assert client.post(
            "/api/session/start", headers=authenticated | {"Origin": f"http://{host}"}
        ).status_code == 200


def test_loopback_mode_rejects_remote_and_missing_control_header():
    _, local = setup()
    _, remote = setup(peer="192.168.1.10")
    with local:
        assert local.post("/api/session/start").status_code == 403
    with remote:
        assert remote.get("/api/status").status_code == 403
