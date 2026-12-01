from fastapi.testclient import TestClient
import pytest

from timed_media.app import create_app
from timed_media.controller import Controller, State
from timed_media.media import MockMediaBackend, PlayerStatus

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


def test_preflight_has_role_protection_and_tests_a_track_without_starting_a_round():
    host = "192.168.1.10:8765"
    media = MockMediaBackend()
    controller = Controller(media)
    controller.player = PlayerStatus("paused", media.tracks[0])
    app = create_app(controller, {host}, "host-secret", mock=True, viewer_token="viewer-secret")
    auth = {"Authorization": "Bearer host-secret"}
    viewer = {"Authorization": "Bearer viewer-secret"}
    with TestClient(app, base_url=f"http://{host}", client=("192.168.1.11", 50000)) as client:
        assert client.get("/api/preflight", headers=viewer).status_code == 401
        assert client.post("/api/preflight/next", headers=viewer | CONTROL).status_code == 401
        assert client.post("/api/preflight/next", headers=auth).status_code == 403
        assert client.get("/api/status", headers=auth).status_code == 200
        assert client.get("/api/viewer", headers=viewer).status_code == 200
        check = client.get("/api/preflight", headers=auth).raise_for_status().json()
        assert check["phone_connected"] and check["tv_connected"] and check["track_test_available"]
        assert check["output"] and check["pairing"][0]["base_url"] == f"http://{host}"
        assert check["pairing"][0]["phone_qr"] != check["pairing"][0]["tv_qr"]
        assert "secret" not in str(check)
        switched = client.post("/api/preflight/next", headers=auth | CONTROL).raise_for_status()
        assert switched.json()["id"] == media.tracks[1].id
        status = client.get("/api/status", headers=auth).json()
        assert status["state"] == "idle" and status["player_state"] == "paused" and status["history_count"] == 0
        client.post("/api/session/start", headers=auth | CONTROL).raise_for_status()
        assert client.post("/api/preflight/next", headers=auth | CONTROL).status_code == 409


def test_only_host_can_reveal_current_tv_pin():
    host = "192.168.1.10:8765"
    path = "/api/preflight/tv-pin"
    app = create_app(
        Controller(MockMediaBackend()), {host}, "host-token", mock=True, viewer_token="viewer-token",
        pins={"host": "123456", "viewer": "012345"},
    )
    with TestClient(app, base_url=f"http://{host}", client=("192.168.1.11", 50000)) as client:
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer viewer-token"}).status_code == 401
        response = client.get(path, headers={"Authorization": "Bearer host-token"}).raise_for_status()
        assert response.json() == {"pin": "012345"}
        assert response.headers["Cache-Control"] == "no-store"
    _, local = setup()
    with local:
        assert local.get(path).status_code == 404


def test_tv_qr_pair_requires_host_approval_and_a_one_time_claim(monkeypatch):
    host = "192.168.1.10:8765"
    base = f"http://{host}"
    app = create_app(
        Controller(MockMediaBackend()), {host}, "host-token", mock=True, viewer_token="viewer-token",
        pins={"host": "123456", "viewer": "012345"},
    )
    with TestClient(app, base_url=base, client=("192.168.1.11", 50000)) as tv:
        assert tv.post("/api/tv-pair/start").status_code == 403
        setup = tv.post("/api/tv-pair/start", headers=CONTROL).raise_for_status().json()
        assert setup["qr"] and setup["expires_in"] == 120
        identity = {"pair_id": setup["pair_id"]}
        claim = identity | {"claim": setup["claim"]}
        assert tv.post("/api/tv-pair/claim", json=claim, headers=CONTROL).json() is None
        assert tv.get("/api/tv-pair/approve").status_code == 401
        assert tv.post("/api/tv-pair/approve", json=identity, headers=CONTROL).status_code == 401
        viewer_auth = CONTROL | {"Authorization": "Bearer viewer-token"}
        assert tv.post("/api/tv-pair/approve", json=identity, headers=viewer_auth).status_code == 401
        with TestClient(app, base_url=base, client=("192.168.1.12", 50000)) as phone:
            login = phone.post("/api/auth/host", json={"pin": "123456"}, headers=CONTROL).raise_for_status()
            cookie = login.headers["set-cookie"]
            assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/api/tv-pair/approve" in cookie
            assert phone.get("/api/status").status_code == 401
            assert phone.get("/api/tv-pair/approve").status_code == 204
            assert phone.post("/api/tv-pair/approve", json=identity).status_code == 403
            assert phone.post(
                "/api/tv-pair/approve", json=identity, headers=CONTROL | {"Origin": "http://example.test"}
            ).status_code == 403
            assert phone.post("/api/tv-pair/approve", json=identity, headers=CONTROL).status_code == 204
        wrong = claim | {"claim": "x" * 43}
        assert tv.post("/api/tv-pair/claim", json=wrong, headers=CONTROL).status_code == 404
        assert tv.post("/api/tv-pair/claim", json=claim, headers=CONTROL).json() == {"token": "viewer-token"}
        assert tv.post("/api/tv-pair/claim", json=claim, headers=CONTROL).status_code == 404
        assert tv.get("/api/viewer", headers=viewer_auth).status_code == 200
        assert tv.get("/api/status", headers=viewer_auth).status_code == 401
        monkeypatch.setattr("timed_media.app.PAIR_TTL", 0)
        expired = tv.post("/api/tv-pair/start", headers=CONTROL).raise_for_status().json()
        expired_id = {"pair_id": expired["pair_id"]}
        host_auth = CONTROL | {"Authorization": "Bearer host-token"}
        assert tv.post("/api/tv-pair/approve", json=expired_id, headers=host_auth).status_code == 404


def test_shared_rounds_can_be_replayed_with_fresh_song_numbers(tmp_path):
    from timed_media.playlists import PlaylistStore

    file = tmp_path / "playlists.json"
    store = PlaylistStore(file)
    controller = Controller(MockMediaBackend())
    host = "127.0.0.1:8765"
    app = create_app(controller, {host}, mock=True, playlists=store)
    plan = {
        "name": "Round A", "playlist": "https://open.spotify.com/playlist/" + "A" * 22 + "?si=ignored",
        "first_track": "https://open.spotify.com/intl-de/track/" + "B" * 22,
        "pattern": "Three lines",
    }
    with TestClient(app, base_url=f"http://{host}", client=("127.0.0.1", 50000)) as client:
        for slot in range(1, 6):
            assert client.put(f"/api/playlists/{slot}", json=plan, headers=CONTROL).status_code == 200
        assert len(client.get("/api/playlists").json()) == 5
        assert len(PlaylistStore(file).entries) == 5
        assert client.post("/api/playlists/1/open", headers=CONTROL).status_code == 204
        first = client.post("/api/playlists/1/start", json={"duration": 20}, headers=CONTROL).json()
        assert (first["round_number"], first["song_number"], first["winning_pattern"]) == (1, 1, "Three lines")
        assert client.post("/api/playlists/2/start", headers=CONTROL).status_code == 409
        client.post("/api/session/stop", headers=CONTROL)
        second = client.post("/api/playlists/1/start", headers=CONTROL).json()
        assert (second["round_number"], second["song_number"]) == (2, 1)
        assert second["track"]["id"] != first["track"]["id"]
        assert [row["round_number"] for row in client.get("/api/history").json()] == [1, 2]
        assert client.request(
            "DELETE", "/api/playlists/1", headers=CONTROL,
            json={"confirm": plan["name"], "playlist": "spotify:playlist:" + "A" * 22},
        ).status_code == 204
        assert len(client.get("/api/history").json()) == 2
        assert "1" not in client.get("/api/playlists").json()


def test_playlist_links_reject_untrusted_urls_and_start_without_track_link():
    _, client = setup()
    plan = {"name": "Manual round", "playlist": "spotify:playlist:" + "A" * 22}
    with client:
        for invalid in (
            "http://open.spotify.com/playlist/" + "A" * 22,
            "https://open.spotify.com.attacker.invalid/playlist/" + "A" * 22,
            "spotify:playlist:" + "A" * 22 + '"\nplay',
        ):
            assert client.put(
                "/api/playlists/1", json=plan | {"playlist": invalid}, headers=CONTROL,
            ).status_code == 422
        assert client.put("/api/playlists/1", json=plan, headers=CONTROL).status_code == 200
        started = client.post("/api/playlists/1/start", headers=CONTROL).raise_for_status()
        assert started.json()["round_name"] == "Manual round"


def test_audio_outputs_are_shared_and_require_lan_credentials():
    host = "192.168.1.10:8765"
    _, client = setup(host, token="test-secret", peer="192.168.1.11")
    auth = {"Authorization": "Bearer test-secret"}
    with client:
        assert client.get("/api/audio").status_code == 401
        assert client.put("/api/audio", json={"device": 2}, headers=auth).status_code == 403
        assert client.get("/api/audio", headers=auth).json()["selected"] == 1
        set_device = client.put("/api/audio", json={"device": 2}, headers=auth | CONTROL)
        assert set_device.json()["selected"] == 2
        assert client.get("/api/audio", headers=auth).json()["selected"] == 2
        assert client.put("/api/audio", json={"device": "2"}, headers=auth | CONTROL).status_code == 422
        assert client.put("/api/audio", json={"device": 99}, headers=auth | CONTROL).status_code == 503


def test_playlist_backup_round_trip_preserves_active_round_and_disk(tmp_path):
    from timed_media.playlists import PlaylistStore

    store = PlaylistStore(tmp_path / "playlists.json")
    controller = Controller(MockMediaBackend())
    host = "127.0.0.1:8765"
    app = create_app(controller, {host}, mock=True, playlists=store)
    with TestClient(app, base_url=f"http://{host}", client=("127.0.0.1", 50000)) as client:
        plan = {
            "name": "Dreifach-Bingo 🎵", "playlist": "spotify:playlist:" + "A" * 22,
            "first_track": "spotify:track:" + "B" * 22, "pattern": "Three lines", "shuffle": True,
            "song_total": 25,
            "settings": {"duration": 45, "gap": 5, "start_mode": "offset", "offset": 10},
        }
        client.put("/api/playlists/5", json=plan, headers=CONTROL).raise_for_status()
        saved = client.get("/api/playlists/export").json()
        normalized = plan | {"settings": plan["settings"] | {"fade": False}}
        assert saved == {"version": 1, "playlists": {"5": normalized}}
        client.post("/api/playlists/5/start", headers=CONTROL).raise_for_status()
        client.put("/api/playlists/1", json=plan | {"name": "To replace"}, headers=CONTROL).raise_for_status()
        restored = client.put("/api/playlists", json=saved, headers=CONTROL)
        assert restored.json() == {"5": normalized}
        assert PlaylistStore(store.path).entries[5].model_dump() == normalized
        assert len(PlaylistStore(store.path).entries) == 1
        assert client.get("/api/status").json()["state"] == "playing"
        assert len(client.get("/api/history").json()) == 1


def test_backup_import_rejects_invalid_files_without_replacing_slots():
    _, client = setup()
    plan = {"name": "Saved", "playlist": "spotify:playlist:" + "A" * 22}
    with client:
        client.put("/api/playlists/1", json=plan, headers=CONTROL).raise_for_status()
        original = client.get("/api/playlists").json()
        for invalid in (
            {"version": 2, "playlists": {}},
            {"version": 1, "playlists": {"13": plan}},
            {"version": 1, "playlists": {"2": plan, "3": plan | {"playlist": "bad"}}},
        ):
            assert client.put("/api/playlists", json=invalid, headers=CONTROL).status_code == 422
            assert client.get("/api/playlists").json() == original


def test_playlist_backups_keep_lan_auth_and_control_header_requirements():
    _, client = setup("192.168.1.10:8765", token="test-secret", peer="192.168.1.11")
    auth = {"Authorization": "Bearer test-secret"}
    backup = {"version": 1, "playlists": {}}
    with client:
        assert client.get("/api/playlists/export").status_code == 401
        assert client.get("/api/playlists/export", headers=auth).json() == backup
        assert client.put("/api/playlists", json=backup, headers=CONTROL).status_code == 401
        assert client.put("/api/playlists", json=backup, headers=auth).status_code == 403
        assert client.put("/api/playlists", json=backup, headers=auth | CONTROL).status_code == 200


def test_reset_and_delete_require_current_playlist_name_and_reset_keeps_history():
    _, client = setup()
    plan = {"name": "Round A", "playlist": "spotify:playlist:" + "A" * 22,
            "first_track": "spotify:track:" + "B" * 22}
    with client:
        for slot, name in [(1, "Round A"), (2, "Other round")]:
            client.put(f"/api/playlists/{slot}", json=plan | {"name": name}, headers=CONTROL).raise_for_status()
        client.post("/api/playlists/1/start", headers=CONTROL).raise_for_status()
        client.post("/api/playback/next", headers=CONTROL).raise_for_status()
        reset = {"confirm": plan["name"], "playlist": plan["playlist"],
                 "first_track": plan["first_track"], "expected_round": 1}
        assert client.post("/api/playlists/1/reset", headers=CONTROL).status_code == 422
        assert client.post("/api/playlists/1/reset", json=reset | {"confirm": "Wrong"}, headers=CONTROL).status_code == 409
        assert client.post("/api/playlists/2/reset", json=reset | {"confirm": "Other round"}, headers=CONTROL).status_code == 409
        assert client.get("/api/status").json()["song_number"] == 2
        result = client.post("/api/playlists/1/reset", json=reset, headers=CONTROL).raise_for_status().json()
        assert (result["state"], result["player_state"], result["song_number"]) == ("stopped", "paused", 0)
        assert result["round_slot"] == 1
        assert result["round_number"] == 2 and result["history_count"] == 2
        assert client.post("/api/playlists/1/reset", json=reset, headers=CONTROL).status_code == 409
        restarted = client.post("/api/playlists/1/start", headers=CONTROL).raise_for_status().json()
        assert (restarted["round_number"], restarted["song_number"]) == (2, 1)
        deletion = {"confirm": plan["name"], "playlist": plan["playlist"]}
        assert client.delete("/api/playlists/1", headers=CONTROL).status_code == 422
        assert client.request(
            "DELETE", "/api/playlists/1", json=deletion | {"confirm": "Wrong"}, headers=CONTROL,
        ).status_code == 409
        assert client.request(
            "DELETE", "/api/playlists/1", json=deletion, headers=CONTROL,
        ).status_code == 204
        assert client.get("/api/status").json()["state"] == "playing"


def test_tv_token_can_read_only_sanitized_status_and_host_controls_reveal():
    controller = Controller(MockMediaBackend())
    host = "192.168.1.10:8765"
    app = create_app(controller, {host}, token="host", viewer_token="tv", mock=True)
    control = {"Authorization": "Bearer host"} | CONTROL
    viewer = {"Authorization": "Bearer tv"}
    with TestClient(app, base_url=f"http://{host}", client=("192.168.1.11", 50000)) as client:
        assert client.get("/viewer").status_code == 200
        assert client.get("/api/viewer", headers=control).status_code == 401
        assert client.get("/api/status", headers=viewer).status_code == 401
        assert client.get("/api/history", headers=viewer).status_code == 401
        assert client.get("/api/playlists", headers=viewer).status_code == 401
        assert client.post("/api/session/stop", headers=viewer | CONTROL).status_code == 401
        client.post("/api/session/start", headers=control).raise_for_status()
        status = client.get("/api/viewer", headers=viewer).json()
        assert status["song_number"] == 1 and status["title"] is None and status["artist"] is None
        assert "track" not in status and "config" not in status
        payload = {"reveal": True, "round_number": 1, "song_number": 1}
        assert client.post("/api/viewer/reveal", headers=viewer | CONTROL, json=payload).status_code == 401
        client.post("/api/viewer/reveal", headers=control, json=payload).raise_for_status()
        assert client.get("/api/viewer", headers=viewer).json()["title"] == "Midnight Drive"
        client.post("/api/viewer/reveal", headers=control, json=payload | {"reveal": False}).raise_for_status()
        assert client.get("/api/viewer", headers=viewer).json()["title"] is None
        client.post("/api/viewer/reveal", headers=control, json=payload).raise_for_status()
        client.post("/api/playback/next", headers=control).raise_for_status()
        assert client.get("/api/viewer", headers=viewer).json()["title"] is None
        assert client.post("/api/viewer/reveal", headers=control, json=payload).status_code == 409


def test_startup_seeds_fill_empty_slots_once_and_preserve_local_changes(tmp_path):
    import json

    from timed_media.playlists import PlaylistStore

    data = tmp_path / "data.json"
    seeds = tmp_path / "playlists"
    seeds.mkdir()
    legacy = {"name": "Existing", "playlist": "spotify:playlist:" + "A" * 22}
    data.write_text(json.dumps({"1": legacy}))
    (seeds / "01-plan.json").write_text(json.dumps(
        {"version": 1, "playlists": {"1": legacy | {"name": "Would overwrite"}, "7": legacy | {"name": "Seeded"}}}
    ))
    (seeds / "02-single.json").write_text(json.dumps(legacy | {"slot": 8, "name": "Single seed"}))
    (seeds / "03-invalid.json").write_text("not json")
    store = PlaylistStore(data)
    app = create_app(Controller(MockMediaBackend()), {"127.0.0.1:8765"}, mock=True, playlists=store, seed_dir=seeds)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        slots = client.get("/api/playlists").json()
        assert {slot: plan["name"] for slot, plan in slots.items()} == {
            "1": "Existing", "7": "Seeded", "8": "Single seed",
        }
        client.put("/api/playlists/7", headers=CONTROL, json=legacy | {"name": "Edited"}).raise_for_status()
        client.request("DELETE", "/api/playlists/8", headers=CONTROL, json={
            "confirm": "Single seed", "playlist": legacy["playlist"],
        }).raise_for_status()
    new_store = PlaylistStore(data)
    new_store.load_seeds(seeds)
    assert {slot: plan.name for slot, plan in new_store.entries.items()} == {1: "Existing", 7: "Edited"}
    (seeds / "04-new.json").write_text(json.dumps(legacy | {"slot": 9, "name": "New"}))
    new_store.load_seeds(seeds)
    assert new_store.entries[9].name == "New"


def test_six_digit_pin_sign_in_keeps_lan_roles_separate():
    host = "192.168.1.10:8765"
    app = create_app(
        Controller(MockMediaBackend()), {host}, token="host-session", viewer_token="viewer-session",
        mock=True, pins={"host": "001234", "viewer": "567890"},
    )
    with TestClient(app, base_url=f"http://{host}", client=("192.168.1.11", 50000)) as client:
        assert client.post("/api/auth/host", json={"pin": "001234"}).status_code == 403
        assert client.post(
            "/api/auth/host", json={"pin": "001234"}, headers=CONTROL | {"Origin": "http://evil.invalid"},
        ).status_code == 403
        assert client.post("/api/auth/host", json={"pin": 1234}, headers=CONTROL).status_code == 422
        assert client.post("/api/auth/host", json={"pin": "567890"}, headers=CONTROL).status_code == 401
        host_login = client.post("/api/auth/host", json={"pin": "001234"}, headers=CONTROL).raise_for_status()
        tv_login = client.post("/api/auth/viewer", json={"pin": "567890"}, headers=CONTROL).raise_for_status()
        assert host_login.headers["Cache-Control"] == "no-store"
        control = {"Authorization": f"Bearer {host_login.json()['token']}"} | CONTROL
        viewer = {"Authorization": f"Bearer {tv_login.json()['token']}"}
        assert client.get("/api/status", headers=control).status_code == 200
        assert client.get("/api/viewer", headers=viewer).status_code == 200
        assert client.post("/api/session/start", headers=viewer | CONTROL).status_code == 401


def test_pin_attempt_limit_is_shared_across_ips_and_expires(monkeypatch):
    from types import SimpleNamespace

    import timed_media.app as module

    clocks = [100.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clocks[0]))
    host = "192.168.1.10:8765"
    app = create_app(
        Controller(MockMediaBackend()), {host}, token="host-session", viewer_token="viewer-session",
        mock=True, pins={"host": "001234", "viewer": "567890"},
    )
    with TestClient(app, base_url=f"http://{host}", client=("192.168.1.11", 50000)) as client:
        for _ in range(5):
            assert client.post("/api/auth/host", json={"pin": "000000"}, headers=CONTROL).status_code == 401
        other = TestClient(app, base_url=f"http://{host}", client=("192.168.1.12", 50000))
        blocked = other.post("/api/auth/host", json={"pin": "001234"}, headers=CONTROL)
        assert blocked.status_code == 429
        assert blocked.headers["Retry-After"] == "60"
        assert other.post("/api/auth/viewer", json={"pin": "567890"}, headers=CONTROL).status_code == 200
        clocks[0] += 60
        assert other.post("/api/auth/host", json={"pin": "001234"}, headers=CONTROL).status_code == 200


def test_host_can_switch_saved_playlists_from_paused_round_with_total_and_shuffle():
    controller, client = setup()
    first = {"name": "Round A", "playlist": "spotify:playlist:" + "A" * 22,
             "first_track": "spotify:track:" + "B" * 22, "song_total": 12, "shuffle": False}
    second = first | {"name": "Round B", "playlist": "spotify:playlist:" + "C" * 22, "song_total": 26}
    with client:
        saved = client.put("/api/playlists/1", json=first, headers=CONTROL).raise_for_status().json()
        assert saved["shuffle"] is True
        client.put("/api/playlists/2", json=second, headers=CONTROL).raise_for_status()
        started = client.post("/api/playlists/1/start", headers=CONTROL).raise_for_status().json()
        assert (started["song_number"], started["song_total"]) == (1, 12)
        assert controller.media.shuffle
        client.post("/api/session/pause", headers=CONTROL).raise_for_status()
        switch = {"expected_round": 1, "config": {"duration": 15},
                  "playlist": second["playlist"], "first_track": second["first_track"]}
        same = switch | {"playlist": first["playlist"]}
        assert client.post("/api/playlists/1/switch", json=same, headers=CONTROL).status_code == 409
        controller.media.shuffle = False
        assert client.post(
            "/api/playlists/2/switch", json=switch | {"expected_round": 2}, headers=CONTROL,
        ).status_code == 409
        assert client.get("/api/status").json()["state"] == "paused"
        switched = client.post("/api/playlists/2/switch", json=switch, headers=CONTROL).raise_for_status().json()
        assert (switched["round_number"], switched["song_number"], switched["song_total"]) == (2, 1, 26)
        assert switched["state"] == "playing" and controller.media.shuffle
        assert client.get("/api/viewer").json()["song_total"] == 26
        assert [entry["outcome"] for entry in client.get("/api/history").json()] == ["stopped", "playing"]


@pytest.mark.parametrize("skip", [False, True])
def test_bingo_credits_stop_any_round_and_allow_full_list(skip):
    clock = [0.0]
    controller = Controller(MockMediaBackend(clock=lambda: clock[0]), clock=lambda: clock[0])
    host = "127.0.0.1:8765"
    app = create_app(controller, {host}, mock=True)
    plan = {"name": "Triple", "playlist": "spotify:playlist:" + "A" * 22,
            "first_track": "spotify:track:" + "B" * 22, "pattern": "One line"}
    confirm = {"round_number": 1, "song_number": 2}
    with TestClient(app, base_url=f"http://{host}", client=("127.0.0.1", 50000)) as client:
        client.put("/api/playlists/1", json=plan, headers=CONTROL).raise_for_status()
        first = client.post("/api/playlists/1/start", headers=CONTROL).raise_for_status().json()
        clock[0] = 4
        second = client.post("/api/playback/next", headers=CONTROL).raise_for_status().json()
        clock[0] = 7
        assert client.post("/api/bingo/confirm", json=confirm, headers=CONTROL).status_code == 409
        assert client.get("/api/viewer").json()["credits"] is None
        client.post("/api/bingo", headers=CONTROL).raise_for_status()
        assert client.post(
            "/api/bingo/confirm", json=confirm | {"song_number": 1}, headers=CONTROL
        ).status_code == 409
        result = client.post(
            "/api/bingo/confirm", json=confirm | {"winner": "Alex"}, headers=CONTROL,
        ).raise_for_status().json()
        assert result["state"] == "stopped" and result["player_state"] == "paused"
        current = client.get("/api/viewer").json()
        assert current["bingo_confirmed"]
        assert [(item["number"], item["title"]) for item in current["credits"]["songs"]] == [
            (1, first["track"]["title"]), (2, second["track"]["title"]),
        ]
        assert current["credits"]["seconds_per_song"] == 3
        assert current["credits"]["intro_seconds"] == 4
        assert current["credits"]["intro_text"] == "Danke fürs Spielen!"
        assert current["credits"]["winner"] == "Alex"
        clock[0] += 4
        assert client.get("/api/viewer").json()["credits"]["elapsed"] == 4
        assert client.post("/api/bingo/confirm", json=confirm, headers=CONTROL).status_code == 409
        if skip:
            skipped = client.post("/api/bingo/credits/hidden", json=confirm, headers=CONTROL).raise_for_status().json()
            assert skipped["credits_display"] == "hidden"
        else:
            clock[0] += 6
        finished = client.get("/api/viewer").json()
        assert finished["credits"] is None and finished["bingo_confirmed"]
        assert finished["played_list"] is None
        assert client.post("/api/bingo/credits/list", json=confirm | {"round_number": 2}, headers=CONTROL).status_code == 409
        listed = client.post("/api/bingo/credits/list", json=confirm, headers=CONTROL).raise_for_status().json()
        assert listed["credits_display"] == "list"
        assert client.get("/api/viewer").json()["played_list"] == current["credits"]["songs"]
        client.post("/api/bingo/credits/hidden", json=confirm, headers=CONTROL).raise_for_status()
        assert client.get("/api/viewer").json()["played_list"] is None
        client.post("/api/bingo/credits/list", json=confirm, headers=CONTROL).raise_for_status()
        client.post("/api/playlists/1/start", headers=CONTROL).raise_for_status()
        next_round = client.get("/api/viewer").json()
        assert not next_round["bingo_confirmed"] and next_round["played_list"] is None


def test_tv_title_and_live_total_are_available_without_revealing_song():
    _, client = setup()
    plan = {"name": "Küchen-Bingo", "playlist": "spotify:playlist:" + "A" * 22,
            "first_track": "spotify:track:" + "B" * 22}
    with client:
        client.put("/api/playlists/1", json=plan, headers=CONTROL).raise_for_status()
        client.post("/api/playlists/1/start", headers=CONTROL).raise_for_status()
        assert client.get("/api/viewer").json()["song_total"] is None
        saved = client.patch("/api/playlists/1/total", json={"song_total": 25}, headers=CONTROL)
        assert saved.raise_for_status().json()["song_total"] == 25
        playback = client.post("/api/playback/full-song", headers=CONTROL).raise_for_status().json()
        assert playback["full_song"] and playback["song_number"] == 1
        visible = client.get("/api/viewer").json()
        assert visible["playlist_title"] == "Küchen-Bingo" and visible["song_total"] == 25
        assert visible["title"] is None and visible["full_song"]


def test_playlist_estimate_and_timing_follow_the_active_round(tmp_path):
    from timed_media.playlists import PlaylistStore

    store = PlaylistStore(tmp_path / "playlists.json")
    host = "127.0.0.1:8765"
    app = create_app(Controller(MockMediaBackend()), {host}, mock=True, playlists=store)
    one = {"name": "One", "playlist": "spotify:playlist:" + "A" * 22,
           "first_track": "spotify:track:" + "B" * 22, "song_total": 3}
    two = one | {"name": "Two", "playlist": "spotify:playlist:" + "C" * 22, "song_total": 5}
    with TestClient(app, base_url=f"http://{host}", client=("127.0.0.1", 50000)) as client:
        for slot, plan in [(1, one), (2, two)]:
            client.put(f"/api/playlists/{slot}", json=plan, headers=CONTROL).raise_for_status()
        client.patch(
            "/api/playlists/1/settings", json={"playlist": one["playlist"], "settings": {"duration": 15, "gap": 2}},
            headers=CONTROL,
        ).raise_for_status()
        first = {"seconds": 49, "song_count": 3, "playlist_title": "One"}
        assert client.get("/api/status?preview_slot=1").json()["session_estimate"] == first
        assert client.get("/api/viewer").json()["session_estimate"] is None
        client.post("/api/playlists/1/start", headers=CONTROL).raise_for_status()
        client.patch(
            "/api/playlists/2/settings", json={"playlist": two["playlist"], "settings": {"duration": 45, "gap": 5}},
            headers=CONTROL,
        ).raise_for_status()
        assert client.get("/api/status?preview_slot=2").json()["session_estimate"] == first
        assert client.get("/api/viewer").json()["session_estimate"] == first
        switch = {"expected_round": 1, "playlist": two["playlist"], "first_track": two["first_track"]}
        client.post("/api/playlists/2/switch", json=switch, headers=CONTROL).raise_for_status()
        second = {"seconds": 245, "song_count": 5, "playlist_title": "Two"}
        assert client.get("/api/status?preview_slot=1").json()["session_estimate"] == second
        assert client.get("/api/viewer").json()["session_estimate"] == second
        client.put("/api/playlists/2", json=two, headers=CONTROL).raise_for_status()
        assert PlaylistStore(store.path).entries[2].settings.duration == 45
        client.patch(
            "/api/playlists/2/settings", json={"playlist": two["playlist"], "settings": {"duration": 20, "gap": 0}},
            headers=CONTROL,
        ).raise_for_status()
        assert client.get("/api/viewer").json()["session_estimate"]["seconds"] == 100
        assert client.get("/api/config").json()["duration"] == 20


def test_guest_list_persists_and_welcome_is_an_independent_viewer_sequence(tmp_path):
    from timed_media.playlists import PlaylistStore

    store = PlaylistStore(tmp_path / "playlists.json")
    clock = [0.0]
    controller = Controller(MockMediaBackend(clock=lambda: clock[0]), clock=lambda: clock[0])
    host = "127.0.0.1:8765"
    app = create_app(controller, {host}, mock=True, playlists=store)
    with TestClient(app, base_url=f"http://{host}", client=("127.0.0.1", 50000)) as client:
        assert client.post("/api/viewer/welcome", headers=CONTROL).status_code == 409
        event = {"guests": ["Anne", "Jo"], "credits_message": "Danke, Team!"}
        client.put("/api/event", json=event, headers=CONTROL).raise_for_status()
        assert PlaylistStore(store.path).event.model_dump() == event
        assert client.get("/api/viewer").json()["welcome"] is None
        client.post("/api/session/start", headers=CONTROL).raise_for_status()
        client.post("/api/viewer/welcome", headers=CONTROL).raise_for_status()
        clock[0] = 3.1
        viewer = client.get("/api/viewer").json()
        assert viewer["welcome"] == {"elapsed": 3.1, "seconds_per_guest": 3, "guests": ["Anne", "Jo"]}
        assert viewer["state"] == "playing" and viewer["song_number"] == 1
        clock[0] = 6
        assert client.get("/api/viewer").json()["welcome"] is None
        client.post("/api/bingo", headers=CONTROL).raise_for_status()
        client.post(
            "/api/bingo/confirm", json={"round_number": 1, "song_number": 1}, headers=CONTROL,
        ).raise_for_status()
        assert client.get("/api/viewer").json()["credits"]["intro_text"] == "Danke, Team!"
