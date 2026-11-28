import asyncio

import pytest

from timed_media.controller import Conflict, Controller, Settings, State
from timed_media.media import MediaError, MockMediaBackend, Track


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def scenario(duration=10, gap=3, first=100):
    clock = Clock()
    media = MockMediaBackend(
        [Track("1", "One", "Artist", first), Track("2", "Two", "Artist", 100),
         Track("3", "Three", "Artist", 100)], clock,
    )
    controller = Controller(media, clock)

    async def step(seconds):
        clock.now += seconds
        await controller.tick()
        return controller.status()

    return controller, media, clock, step, Settings(duration=duration, gap=gap)


def test_start_advance_with_gap():
    async def check():
        controller, media, _, step, settings = scenario()
        status = await controller.command("start", settings)
        assert (status.state, status.song_number, status.playback_remaining) == (State.PLAYING, 1, 10)
        assert (await step(10)).state == State.GAP
        assert (await media.get_status()).state == "paused"
        assert (await step(2)).gap_remaining == 1
        status = await step(1)
        assert (status.state, status.track.id, status.playback_remaining) == (State.PLAYING, "2", 10)
        assert controller.history[0].played_seconds == 10
        assert controller.history[0].outcome == "completed"
    asyncio.run(check())


@pytest.mark.parametrize("action", ["pause", "bingo"])
def test_pause_freezes_song_and_gap(action):
    async def check():
        c, media, _, step, settings = scenario()
        await c.command("start", settings)
        await step(4)
        assert (await c.command(action)).pause_reason == ("bingo" if action == "bingo" else "host")
        assert (await step(50)).playback_remaining == 6
        await c.command("resume")
        assert (await step(6)).state == State.GAP
        await step(1)
        await c.command(action)
        assert (await step(50)).gap_remaining == 2
        await c.command("resume")
        assert (await step(2)).track.id == "2"
    asyncio.run(check())


def test_stop_and_shutdown():
    async def check():
        c, media, _, step, settings = scenario()
        await c.command("start", settings)
        await step(10)
        assert (await c.command("stop")).state == State.STOPPED
        assert (await step(50)).track.id == "1"
        await c.command("start")
        await c.shutdown()
        assert (await media.get_status()).state == "paused"
        assert c.history[-1].outcome == "stopped"
        with pytest.raises(Conflict):
            await c.command("start")
    asyncio.run(check())


def test_manual_controls_are_serialized():
    async def check():
        c, _, _, step, settings = scenario()
        await c.command("start", settings)
        await step(4)
        first, second = await asyncio.gather(c.command("next"), c.command("next"), return_exceptions=True)
        assert first.track.id == "2"
        assert first.playback_remaining == 10
        assert isinstance(second, Conflict)
        await step(1)
        status = await c.command("restart")
        assert status.track.id == "2" and status.position == 0 and status.playback_remaining == 10
        await step(1)
        assert (await c.command("previous")).track.id == "1"
        assert [entry.outcome for entry in c.history] == ["skipped", "restarted", "skipped", "playing"]
    asyncio.run(check())


@pytest.mark.parametrize("gap", [0, 3])
def test_natural_advance_does_not_skip_new_song(gap):
    async def check():
        c, media, _, step, settings = scenario(first=5, gap=gap)
        await c.command("start", settings)
        await step(4.9)
        status = await step(0.2)
        if gap:
            assert status.state == State.GAP
            assert (await media.get_status()).state == "paused"
            status = await step(gap)
        assert status.track.id == "2" and status.state == State.PLAYING
        assert c.history[0].outcome == "completed"
        assert c.history[0].played_seconds == 5
    asyncio.run(check())


def test_external_pause_and_external_track_change():
    async def check():
        c, media, _, step, settings = scenario()
        await c.command("start", settings)
        await step(1)
        await media.pause()
        status = await step(0.5)
        assert status.pause_reason == "spotify" and status.playback_remaining == 9
        await c.command("resume")
        await media.next_track()
        assert (await step(0.5)).state == State.GAP
        assert c.history[0].outcome == "changed"
        assert (await step(3)).track.id == "2"
    asyncio.run(check())


def test_continue_and_clamped_offset():
    async def check():
        c, media, _, _, _ = scenario(first=5)
        await media.seek(2)
        assert (await c.command("start", Settings(start_mode="continue"))).position == 2
        await c.command("stop")
        assert (await c.command("start", Settings(start_mode="offset", offset=500))).position == 4
    asyncio.run(check())


def test_backend_failure_stops_scheduler(monkeypatch):
    async def check():
        c, media, _, step, settings = scenario()
        await c.command("start", settings)

        async def fail():
            raise MediaError("Player disappeared")

        monkeypatch.setattr(media, "get_status", fail)
        status = await step(1)
        assert status.state == State.ERROR and "Player disappeared" in status.last_error
        assert c.history[0].outcome == "error"
        assert (await step(100)).history_count == 1
    asyncio.run(check())


def test_waits_for_pause_confirmation(monkeypatch):
    async def check():
        c, media, _, step, settings = scenario()
        await c.command("start", settings)
        await step(2)
        original = media.get_status
        pending = False

        async def delayed_pause():
            nonlocal pending
            pending = True

        async def report():
            nonlocal pending
            status = await original()
            if pending:
                pending = False
                media.state = "paused"
            return status

        monkeypatch.setattr(media, "pause", delayed_pause)
        monkeypatch.setattr(media, "get_status", report)
        status = await c.command("bingo")
        assert status.state == State.PAUSED
        assert status.player_state == "paused"
        assert status.playback_remaining == 8
    asyncio.run(check())


def test_previous_handles_players_that_restart_from_inside_song(monkeypatch):
    async def check():
        c, media, _, step, _ = scenario()
        await c.command("start", Settings(start_mode="offset", offset=30))
        await c.command("next")
        await step(1)
        original = media.previous_track

        async def previous():
            if (await media.get_status()).position > 3:
                await media.seek(0)
            else:
                await original()

        monkeypatch.setattr(media, "previous_track", previous)
        result = await c.command("previous")
        assert result.track.id == "1" and result.position == 30
    asyncio.run(check())


def test_playing_duration_adjusts_for_time_already_played():
    async def check():
        c, _, clock, step, settings = scenario()
        await c.command("start", settings)
        await step(4)
        clock.now += 1
        changed = await c.settings(Settings(duration=20, gap=3))
        assert changed.playback_remaining == 15
        assert (await step(14)).state == State.PLAYING
        assert (await c.settings(Settings(duration=15, gap=3))).playback_remaining == 0
        assert (await step(0)).state == State.GAP
        assert c.history[0].played_seconds == 19
    asyncio.run(check())


def test_shortened_paused_excerpt_and_updated_paused_gap_do_not_resume_the_old_song():
    async def check():
        c, media, _, step, settings = scenario()
        await c.command("start", settings)
        await step(6)
        await c.command("bingo")
        changed = await c.settings(Settings(duration=5, gap=6))
        assert changed.playback_remaining == 0 and changed.state == State.PAUSED
        assert (await c.command("resume")).state == State.GAP
        assert (await media.get_status()).state == "paused"
        await step(4)
        await c.command("pause")
        changed = await c.settings(Settings(duration=10, gap=2))
        assert changed.gap_remaining == 0 and changed.paused_from == State.GAP
        assert (await step(100)).state == State.PAUSED
        changed = await c.settings(Settings(duration=10, gap=7))
        assert changed.gap_remaining == 3
        await c.command("resume")
        assert (await step(2)).gap_remaining == 1
        assert (await step(1)).track.id == "2"
    asyncio.run(check())
