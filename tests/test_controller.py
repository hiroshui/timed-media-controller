import asyncio
from types import SimpleNamespace

import pytest

from timed_media.controller import Conflict, Controller, Round, Settings, State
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


@pytest.mark.parametrize("externally_paused", [False, True])
def test_timed_pause_skips_the_extra_probe_and_counts_player_position(externally_paused, caplog):
    async def check():
        clock = Clock()
        calls = []

        class DelayedPlayer(MockMediaBackend):
            async def get_status(self):
                calls.append("probe")
                clock.now += 0.4
                return await super().get_status()

            async def pause_and_get_status(self):
                calls.append("pause snapshot")
                clock.now += 0.1
                prior = self.state
                await MockMediaBackend.get_status(self)
                self.state = "paused"
                clock.now += 0.4
                return prior, await MockMediaBackend.get_status(self)

        media = DelayedPlayer(clock=clock)
        controller = Controller(media, clock)
        await controller.command("start", Settings(duration=10, gap=3, start_mode="continue"))
        start = clock.now
        if externally_paused:
            clock.now = start + 8
            await MockMediaBackend.get_status(media)
            media.state = "paused"
        clock.now = start + 10
        calls.clear()
        await controller.tick()
        assert calls == ["pause snapshot"]
        if externally_paused:
            assert controller.status().pause_reason == "spotify"
            assert controller.status().playback_remaining == pytest.approx(2)
        else:
            assert controller.status().state == State.GAP
            assert controller.history[0].played_seconds == pytest.approx(10.1)
            assert controller.status().gap_remaining == 3
            assert "Spotify pause snapshot took 0.50s" in caplog.text

    with caplog.at_level("DEBUG", logger="timed_media.controller"):
        asyncio.run(check())


def test_round_checkpoint_restores_paused_at_saved_position_and_time(tmp_path):
    async def check():
        _, media, clock, _, settings = scenario(duration=30)
        path = tmp_path / "round-state.json"
        c = Controller(media, clock, checkpoint_path=path)
        await c.command("start", settings)
        clock.now = 12
        await c.tick()
        await c.shutdown()

        restored = Controller(media, clock, checkpoint_path=path)
        restored.load_checkpoint()
        assert restored.status().recovery_available
        assert restored.status().state == State.STOPPED
        assert restored.history[0].played_seconds == 12
        await media.next_track()
        with pytest.raises(Conflict, match="Select the saved song"):
            await restored.command("restore")
        assert media.state == "playing"
        await media.previous_track()
        await media.pause()
        paused = await restored.command("restore")
        assert paused.state == State.PAUSED and paused.playback_remaining == 18
        assert media.state == "paused"
        clock.now += 20
        await restored.tick()
        assert (await restored.command("resume")).position == 12
        assert restored.status().song_number == 1
        assert restored.status().playback_remaining == 18
        await restored.command("stop")
        reopened = Controller(media, clock, checkpoint_path=path)
        reopened.load_checkpoint()
        assert not reopened.status().recovery_available
        assert reopened.status().history_count == 1

    asyncio.run(check())


def test_checkpoint_retains_remaining_gap_and_the_prepared_song(tmp_path):
    async def check():
        _, media, clock, _, settings = scenario(first=5, gap=3)
        path = tmp_path / "round-state.json"
        c = Controller(media, clock, checkpoint_path=path)
        await c.command("start", settings)
        clock.now = 5
        await c.tick()
        assert c.status().state == State.GAP
        clock.now = 6
        await c.shutdown()
        reopened = Controller(media, clock, checkpoint_path=path)
        reopened.load_checkpoint()
        assert (await reopened.command("restore")).gap_remaining == 2
        await reopened.command("resume")
        clock.now = 8
        await reopened.tick()
        assert reopened.status().track.id == "2"
        assert reopened.status().song_number == 2

    asyncio.run(check())


def test_fade_replaces_gap_and_restores_player_volume():
    async def check():
        c, media, _, step, _ = scenario()
        await media.set_volume(72)
        await c.command("start", Settings(duration=10, gap=5, fade=True))
        await step(8)
        assert media.volume == 72
        await step(1)
        assert media.volume == 36
        second = await step(1)
        assert (second.state, second.song_number, second.gap_remaining) == (State.PLAYING, 2, 0)
        assert media.volume == 0
        await step(1)
        assert media.volume == 36
        await step(1)
        assert media.volume == 72
        await step(7)
        assert media.volume == 36
        await c.command("pause")
        assert media.volume == 72
        await c.command("resume")
        await step(0.5)
        assert media.volume == 18
        await c.command("stop")
        assert media.volume == 72

    asyncio.run(check())


def test_fade_restores_volume_when_advancement_fails(monkeypatch):
    async def check():
        c, media, _, step, _ = scenario()
        await c.command("start", Settings(duration=10, fade=True))
        await step(9)
        assert media.volume == 50

        async def fail_next():
            raise MediaError("Next failed")

        monkeypatch.setattr(media, "next_track", fail_next)
        assert (await step(1)).state == State.ERROR
        assert media.volume == 100 and media.state == "paused"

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
        assert status.song_number == 2 and status.history_count == 2
        await step(1)
        status = await c.command("previous")
        assert (status.track.id, status.song_number, status.history_count) == ("1", 1, 2)
        assert [entry.outcome for entry in c.history] == ["playing", "skipped"]
        await c.reveal_to_viewers(True, status.round_number, status.song_number)
        assert c.viewer_status().title == "One"
        await step(1)
        with pytest.raises(Conflict, match="already at its first song"):
            await c.command("previous")
        next_song = await c.command("next")
        assert (next_song.track.id, next_song.song_number, next_song.history_count) == ("2", 2, 2)
    asyncio.run(check())


@pytest.mark.parametrize("paused", [False, True])
def test_unchanged_previous_keeps_current_song_countdown_and_position(monkeypatch, paused):
    import timed_media.controller as module

    async def check():
        c, media, _, step, settings = scenario()
        await c.command("start", settings)
        await c.command("next")
        await step(4)
        if paused:
            await c.command("pause")
        attempts = []

        async def same_song():
            attempts.append(True)

        times = iter(range(0, 60, 4))
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: next(times)))
        monkeypatch.setattr(media, "previous_track", same_song)
        with pytest.raises(Conflict, match="Spotify stayed on the current song"):
            await c.command("previous")
        result = c.status()
        assert result.state == (State.PAUSED if paused else State.PLAYING)
        assert (result.song_number, result.playback_remaining, result.position) == (2, 6, 4)
        assert result.player_state == ("paused" if paused else "playing")
        assert result.history_count == 2 and c.history[1].outcome == "playing"
        assert attempts == [True]

    asyncio.run(check())


def test_previous_during_gap_with_next_track_prepared_keeps_song_number():
    async def check():
        c, _, _, step, settings = scenario(first=5)
        await c.command("start", settings)
        await step(4.9)
        assert (await step(0.2)).state == State.GAP
        status = await c.command("previous")
        assert (status.track.id, status.song_number, status.history_count) == ("1", 1, 1)
        assert (await step(5.1)).state == State.GAP
        status = await step(settings.gap)
        assert (status.track.id, status.song_number, status.history_count) == ("2", 2, 2)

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


def test_backend_failure_stops_scheduler(monkeypatch, caplog):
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
    assert "Playback error in round 1 at song 1 (phase=playing, duration=10s, gap=3s)" in caplog.text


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


@pytest.mark.parametrize("action", ["pause", "bingo"])
def test_stale_spotify_position_does_not_turn_pause_into_gap(monkeypatch, action):
    from dataclasses import replace

    async def check():
        c, media, clock, step, settings = scenario()
        await c.command("start", settings)
        await step(6)
        original_status = media.get_status
        original_pause = media.pause

        async def delayed_pause():
            clock.now += 4.1
            await original_pause()

        async def reported_status():
            current = await original_status()
            return replace(current, position=3) if current.state == "paused" else current

        monkeypatch.setattr(media, "pause", delayed_pause)
        monkeypatch.setattr(media, "get_status", reported_status)
        paused = await c.command(action)
        assert paused.paused_from == State.PLAYING and paused.playback_remaining == 4
        assert c.history[0].outcome == "playing"
        resumed = await c.command("resume")
        assert (resumed.state, resumed.track.id, resumed.playback_remaining) == (State.PLAYING, "1", 4)
        monkeypatch.setattr(media, "pause", original_pause)
        assert (await step(4)).state == State.GAP
        assert (await step(3)).track.id == "2"
    asyncio.run(check())


def test_delayed_seek_position_is_confirmed_before_start(monkeypatch):
    from dataclasses import replace

    async def check():
        c, media, _, _, settings = scenario()
        probe = media.get_status
        stale = True

        async def reported_status():
            nonlocal stale
            status = await probe()
            if stale and status.state == "playing":
                stale = False
                return replace(status, position=5)
            return status

        monkeypatch.setattr(media, "get_status", reported_status)
        started = await c.command("start", settings)
        assert started.state == State.PLAYING and started.position == 0
    asyncio.run(check())


def test_consecutive_identical_track_at_natural_end_still_advances():
    async def check():
        c, media, _, step, settings = scenario(first=5)
        media.tracks[1] = Track("1", "Same song again", "Artist", 5)
        await c.command("start", settings)
        await step(4.9)
        assert (await step(0.2)).state == State.GAP
        advanced = await step(3)
        assert (advanced.track.title, advanced.song_number) == ("Same song again", 2)
    asyncio.run(check())


@pytest.mark.parametrize("restarts_in_player", [False, True])
def test_pause_resume_preserves_position_timer_and_song_number(monkeypatch, restarts_in_player):
    async def check():
        c, media, _, step, settings = scenario()
        await c.command("start", settings)
        assert media.shuffle
        await step(4)
        await c.command("pause")
        await step(10)
        native_play = media.play
        native_seek = media.seek
        calls = []

        async def play():
            calls.append("play")
            if restarts_in_player:
                await native_seek(0)
            await native_play()

        async def seek(position):
            calls.append(("seek", position))
            await native_seek(position)

        monkeypatch.setattr(media, "play", play)
        monkeypatch.setattr(media, "seek", seek)
        resumed = await c.command("resume")
        assert resumed.position == 4 and resumed.playback_remaining == 6
        assert resumed.song_number == 1 and resumed.history_count == 1
        assert calls == (["play", ("seek", 4)] if restarts_in_player else ["play"])
        assert (await step(6)).state == State.GAP

    asyncio.run(check())


def test_restart_reuses_history_but_rebases_live_duration_on_new_excerpt():
    async def check():
        c, _, _, step, settings = scenario()
        await c.command("start", settings)
        await step(4)
        await c.command("restart")
        await step(2)
        configured = await c.settings(Settings(duration=8))
        assert configured.song_number == 1 and configured.history_count == 1
        assert configured.playback_remaining == 6
        assert c.history[0].played_seconds == 6

    asyncio.run(check())


def test_full_song_keeps_playing_through_excerpt_deadline_then_uses_normal_gap():
    async def check():
        c, media, _, step, settings = scenario(duration=3, gap=2, first=12)
        await c.command("start", settings)
        await step(2)
        extended = await c.command("full-song")
        assert extended.full_song and extended.playback_remaining == 10
        assert extended.position == 2 and extended.song_number == 1
        assert (await step(3)).state == State.PLAYING
        paused = await c.command("bingo")
        assert paused.full_song and paused.playback_remaining == 7
        updated = await c.settings(Settings(duration=4, gap=2))
        assert updated.state == State.PAUSED and updated.playback_remaining == 7
        await step(100)
        resumed = await c.command("resume")
        assert resumed.position == 5 and resumed.song_number == 1
        gap = await step(7)
        assert gap.state == State.GAP and not gap.full_song
        assert (await media.get_status()).state == "paused"
        following = await step(2)
        assert following.track.id == "2" and following.song_number == 2
        assert following.playback_remaining == 4 and not following.full_song

    asyncio.run(check())


def test_full_song_mode_survives_restart_of_same_song():
    async def check():
        c, _, _, step, settings = scenario(duration=3, gap=2, first=12)
        await c.command("start", settings)
        await step(2)
        await c.command("full-song")
        restarted = await c.command("restart")
        assert restarted.full_song and restarted.song_number == 1
        assert restarted.position == 0 and restarted.playback_remaining == 12

    asyncio.run(check())


def test_shuffled_playlist_rejects_unchanged_spotify_song(monkeypatch):
    from types import SimpleNamespace

    import timed_media.controller as module
    from timed_media.controller import Round

    async def check():
        controller, media, _, _, _ = scenario()
        attempts = []
        now = 0

        def monotonic():
            nonlocal now
            now += 3
            return now

        async def stuck(playlist):
            attempts.append(playlist)
            await media.play()

        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=monotonic))
        monkeypatch.setattr(media, "play_playlist", stuck)
        plan = Round(1, "spotify:playlist:" + "A" * 22, "Test", "One line")
        with pytest.raises(MediaError, match="did not confirm a new song"):
            await controller.start_playlist(plan, Settings())
        assert attempts == [plan.playlist, plan.playlist]
        assert controller.status().state == State.ERROR
        assert (await media.get_status()).state == "paused"
        assert not controller.history

    asyncio.run(check())


def test_fresh_shuffled_song_at_beginning_does_not_receive_an_extra_play(monkeypatch):
    from timed_media.controller import Round

    async def check():
        controller, media, _, _, settings = scenario()

        async def redundant_play():
            pytest.fail("A newly shuffled track is already playing at the requested position.")

        monkeypatch.setattr(media, "play", redundant_play)
        plan = Round(1, "spotify:playlist:" + "A" * 22, "Test", "One line")
        result = await controller.start_playlist(plan, settings)
        assert result.state == State.PLAYING
        assert result.song_number == 1 and result.position == 0

    asyncio.run(check())


@pytest.mark.parametrize("same_playlist", [False, True])
def test_shuffle_fallback_is_limited_to_the_confirmed_playlist(monkeypatch, same_playlist):
    import timed_media.controller as module

    async def check():
        c, media, _, _, settings = scenario()
        first = Round(1, "spotify:playlist:" + "A" * 22, "First round", "One line")
        requested = first if same_playlist else Round(2, "spotify:playlist:" + "B" * 22, "Second round", "One line")
        started = await c.start_playlist(first, settings)
        await c.command("stop")

        async def retained_track(_):
            await media.play()

        times = iter(range(0, 60, 4))
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: next(times)))
        monkeypatch.setattr(media, "play_playlist", retained_track)
        if not same_playlist:
            with pytest.raises(MediaError, match="did not confirm a new song"):
                await c.start_playlist(requested, settings)
            assert (await media.get_status()).track.id == started.track.id
            return
        next_round = await c.start_playlist(requested, settings)
        assert next_round.state == State.PLAYING and next_round.round_number == 2
        assert next_round.song_number == 1 and next_round.track.id != started.track.id

    asyncio.run(check())


def test_playback_logs_confirmed_playlist_switch_and_tracks(caplog):
    from timed_media.controller import Round

    async def check():
        c, _, _, step, settings = scenario()
        first = Round(1, "spotify:playlist:" + "A" * 22, "First round", "One line")
        second = Round(2, "spotify:playlist:" + "B" * 22, "Second\nround", "One line")
        started = await c.start_playlist(first, settings)
        await c.start_playlist(second, settings, expected_round=started.round_number)
        await step(settings.duration)

    with caplog.at_level("DEBUG", logger="timed_media.controller"):
        asyncio.run(check())
    assert "playlist started: 'First round' (slot 1)" in caplog.text
    assert "playlist switched: 'First round' (slot 1) -> 'Second\\nround' (slot 2)" in caplog.text
    assert "Round 2 song 1 started: 'Three' — 'Artist' (duration=10s, gap=3s, fade=False)" in caplog.text
    assert "Round 2 song 1 finished: outcome=completed played=10.00s" in caplog.text
    assert "Round 2 gap after song 1: 3s" in caplog.text
    assert "spotify:playlist:" not in caplog.text


@pytest.mark.parametrize("automatic", [False, True])
def test_next_ignores_rewound_old_track_until_spotify_reports_new_id(monkeypatch, automatic):
    from dataclasses import replace

    async def check():
        c, media, clock, step, settings = scenario()
        await c.command("start", settings)
        original_status = media.get_status
        original_next = media.next_track
        original_pause = media.pause
        pending = False
        stale_seen = False
        pauses = 0

        async def delayed_next():
            nonlocal pending
            pending = True

        async def status():
            nonlocal pending, stale_seen
            if pending and not stale_seen:
                stale_seen = True
                return replace(await original_status(), position=0)
            if pending:
                pending = False
                await original_next()
            return await original_status()

        async def pause():
            nonlocal pauses
            pauses += 1
            await original_pause()

        monkeypatch.setattr(media, "next_track", delayed_next)
        monkeypatch.setattr(media, "get_status", status)
        monkeypatch.setattr(media, "pause", pause)
        if automatic:
            assert (await step(settings.duration)).state == State.GAP
            result = await step(settings.gap)
        else:
            clock.now += 5
            result = await c.command("next")
        assert stale_seen and pauses == int(automatic)
        assert result.state == State.PLAYING
        assert result.track.id == "2" and result.song_number == 2

    asyncio.run(check())
