import asyncio

import pytest

from timed_media.media import MediaError, SpotifyAppleScriptBackend


def test_status_parsing():
    result = SpotifyAppleScriptBackend.parse_status(
        "\x1e".join(("paused", "spotify:track:abc", "Title", "Artist", "158273", "136,496"))
    )
    assert result.track.duration == 158.273
    assert result.position == 136.496
    assert SpotifyAppleScriptBackend.parse_status("stopped").track is None
    with pytest.raises(MediaError):
        SpotifyAppleScriptBackend.parse_status("playing")


def test_pause_snapshot_parses_the_prior_player_state(monkeypatch):
    backend = SpotifyAppleScriptBackend()

    async def read_script(script):
        assert 'if priorState is "playing" then pause' in script
        data = "\x1e".join(("paused", "spotify:track:abc", "Title", "Artist", "180000", "10.1"))
        return "playing\x1f" + data

    monkeypatch.setattr(backend, "_run", read_script)
    prior, status = asyncio.run(backend.pause_and_get_status())
    assert prior == "playing" and status.state == "paused" and status.position == 10.1


def test_osascript_timeout_kills_and_reaps(monkeypatch):
    class Process:
        returncode = None
        calls = 0

        async def communicate(self):
            self.calls += 1
            if self.returncode is None:
                await asyncio.Event().wait()
            return b"", b""

        def kill(self):
            self.returncode = -9

    proc = Process()

    async def launch(*args, **kwargs):
        assert args[:2] == ("/usr/bin/osascript", "-e")
        assert 'application id "com.spotify.client"' in args[2]
        return proc

    monkeypatch.setattr("timed_media.media.sys.platform", "darwin")
    monkeypatch.setattr("timed_media.media.Path.is_file", lambda _: True)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    with pytest.raises(MediaError, match="timeout"):
        asyncio.run(SpotifyAppleScriptBackend(timeout=0.001).play())
    assert proc.returncode == -9 and proc.calls == 2
