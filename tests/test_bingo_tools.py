from datetime import datetime, timezone

from fastapi.testclient import TestClient

from timed_media.app import create_app
from timed_media.controller import Controller, HistoryEntry
from timed_media.media import MockMediaBackend, Track


CONTROL = {"X-Timed-Media-Control": "1"}


def test_optional_cards_are_fixed_for_the_round_and_checked_against_played_songs():
    controller = Controller(MockMediaBackend())
    address = "127.0.0.1:8765"
    app = create_app(controller, {address}, mock=True)
    with TestClient(app, base_url="http://" + address, client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/bingo-tools").json()["deck"] is None
        songs = "title,artist\n" + "\n".join(f"Song {i},Artist" for i in range(10))
        payload = {"songs": songs, "count": 5, "size": 3}
        deck = client.post("/api/bingo-tools/cards", headers=CONTROL, json=payload).raise_for_status().json()
        assert len({tuple(song["title"] for song in grid) for grid in deck["grids"]}) == 5
        started = client.post("/api/session/start", headers=CONTROL).raise_for_status().json()
        assert client.post("/api/bingo-tools/cards", headers=CONTROL, json=payload).status_code == 409
        assert client.get("/api/bingo-tools").json()["deck"]["round_number"] == started["round_number"]
        request = {"number": 1, "pattern": "One line"}
        assert not client.post("/api/bingo-tools/check", headers=CONTROL, json=request).json()["won"]
        for index, song in enumerate(deck["grids"][0][:3]):
            controller.history.append(HistoryEntry(
                index + 2, Track(str(index), song["title"], song["artist"], 30),
                datetime.now(timezone.utc), round_number=started["round_number"], played_seconds=5,
            ))
        assert client.post("/api/bingo-tools/check", headers=CONTROL, json=request).json()["won"]
        first = deck["grids"][0][0]
        controller.history.append(HistoryEntry(
            5, Track("another-version", first["title"], first["artist"], 30),
            datetime.now(timezone.utc), round_number=started["round_number"], played_seconds=5,
        ))
        checked = client.post("/api/bingo-tools/check", headers=CONTROL, json=request).json()
        assert not checked["won"] and checked["ambiguous"] == [first]


def test_guest_opt_in_keeps_playback_under_host_control(monkeypatch):
    address = "192.168.1.10:8765"
    host = CONTROL | {"Authorization": "Bearer host-token"}
    viewer = {"Authorization": "Bearer viewer-token"}
    urls = []
    monkeypatch.setattr("timed_media.app.qr_matrix", lambda url: urls.append(url) or [[True]])
    controller = Controller(MockMediaBackend())
    app = create_app(controller, {address}, "host-token", mock=True, viewer_token="viewer-token")
    with TestClient(app, base_url="http://" + address, client=("192.168.1.11", 50000)) as client:
        path = "/api/bingo-tools/guest"
        assert client.post(path, headers=CONTROL, json={"room": "x" * 16, "table": 3}).status_code == 409
        assert client.put(path, headers=host, json={"enabled": True}).status_code == 409
        client.post("/api/session/start", headers=host).raise_for_status()
        assert client.get("/api/viewer", headers=viewer).json()["guest_qr"] is None
        client.put(path, headers=host, json={"enabled": True}).raise_for_status()
        assert client.get("/api/viewer", headers=viewer).json()["guest_qr"]
        payload = {"room": urls[-1].split("#room=")[1], "table": 3}
        assert client.post(path, json=payload).status_code == 403
        assert client.post(path, headers=CONTROL, json=payload).status_code == 204
        assert client.post(path, headers=CONTROL, json=payload).status_code == 409
        assert client.get("/api/bingo-tools").status_code == 401
        assert controller.status().state == "playing"
        review = "/api/bingo-tools/calls/3/review"
        assert client.post(review, headers=CONTROL | viewer).status_code == 401
        assert client.post(review, headers=host).json()["pause_reason"] == "bingo"
        assert client.get("/api/viewer", headers=viewer).json()["review_table"] == 3
        client.post("/api/session/resume", headers=host).raise_for_status()
        assert client.get("/api/viewer", headers=viewer).json()["review_table"] is None
        client.post("/api/session/stop", headers=host).raise_for_status()
        assert client.post(path, headers=CONTROL, json=payload).status_code == 409
