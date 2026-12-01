"""Single owner of the session and of all media commands."""

import asyncio
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import StrEnum
import logging
from pathlib import Path
import tempfile
import time
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from .media import MediaBackend, MediaError, PauseSnapshotBackend, PlayerStatus, PlaylistBackend, Track, VolumeBackend


logger = logging.getLogger(__name__)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    duration: int = Field(default=30, ge=1, le=3600, strict=True)
    gap: int = Field(default=3, ge=0, le=300, strict=True)
    fade: bool = Field(default=False, strict=True)
    start_mode: Literal["beginning", "offset", "continue"] = "beginning"
    offset: int = Field(default=30, ge=0, le=86400, strict=True)

    @property
    def gap_seconds(self) -> int:
        return 0 if self.fade else self.gap


class State(StrEnum):
    IDLE = "idle"
    PLAYING = "playing"
    PAUSED = "paused"
    GAP = "gap"
    TRANSITIONING = "transitioning"
    ERROR = "error"
    STOPPED = "stopped"


class Conflict(RuntimeError):
    pass


Outcome = Literal["playing", "completed", "skipped", "changed", "stopped", "error"]
CreditsDisplay = Literal["rolling", "list", "hidden"]
CREDITS_INTRO_SECONDS = 4
CREDITS_SONG_SECONDS = 3


@dataclass
class HistoryEntry:
    number: int
    track: Track
    started_at: datetime
    round_number: int = 1
    round_name: str | None = None
    played_seconds: float = 0
    outcome: Outcome = "playing"


@dataclass(frozen=True)
class Round:
    slot: int
    playlist: str
    name: str
    pattern: str
    song_total: int | None = None


class RecoveryPoint(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    phase: Literal[State.PLAYING, State.GAP]
    track_id: str
    track_title: str | None = None
    position: float = Field(ge=0)
    remaining: float = Field(ge=0)
    played: float = Field(ge=0)
    prepared_track: bool
    full_song: bool


class RoundCheckpoint(BaseModel):
    version: Literal[1] = 1
    config: Settings
    round: Round | None
    round_number: int = Field(ge=1)
    history: list[HistoryEntry]
    current: int | None = Field(ge=0)
    recovery: RecoveryPoint | None


class Status(BaseModel):
    state: State
    player_available: bool
    player_state: str | None
    track: Track | None
    position: float
    playback_remaining: float
    full_song: bool
    gap_remaining: float
    song_number: int
    song_total: int | None
    round_number: int
    round_slot: int | None
    round_name: str | None
    winning_pattern: str | None
    config: Settings
    pause_reason: Literal["host", "bingo", "spotify"] | None
    paused_from: State | None
    last_error: str | None
    history_count: int
    viewer_revealed: bool
    bingo_confirmed: bool
    credits_display: CreditsDisplay
    recovery_available: bool
    recovery_track_title: str | None


class CreditSong(BaseModel):
    number: int
    title: str
    artist: str


class ViewerCredits(BaseModel):
    elapsed: float
    seconds_per_song: int
    intro_seconds: int
    intro_text: str
    winner: str | None = None
    songs: list[CreditSong]


class ViewerWelcome(BaseModel):
    elapsed: float
    seconds_per_guest: int
    guests: list[str]


class ViewerStatus(BaseModel):
    state: State
    round_number: int
    song_number: int
    song_total: int | None
    winning_pattern: str | None
    playlist_title: str | None
    remaining: float
    in_gap: bool
    full_song: bool
    title: str | None = None
    artist: str | None = None
    bingo_confirmed: bool = False
    credits: ViewerCredits | None = None
    played_list: list[CreditSong] | None = None
    welcome: ViewerWelcome | None = None


class Controller:
    def __init__(
        self, media: MediaBackend, clock: Callable[[], float] = time.monotonic, *,
        checkpoint_path: Path | None = None,
    ):
        self.media = media
        self.clock = clock
        self.config = Settings()
        self.state = State.IDLE
        self.player: PlayerStatus | None = None
        self.last_error: str | None = None
        self.pause_reason: Literal["host", "bingo", "spotify"] | None = None
        self.history: list[HistoryEntry] = []
        self.entry: HistoryEntry | None = None
        self._current_song: HistoryEntry | None = None
        self._round_number = 1
        self._song_number = 0
        self._round: Round | None = None
        self._confirmed_playlist: str | None = None
        self._viewer_revealed = False
        self._credits_started: float | None = None
        self._credits_display: CreditsDisplay = "hidden"
        self._credits_songs: list[CreditSong] = []
        self._credits_intro = ""
        self._credits_winner: str | None = None
        self._welcome_started: float | None = None
        self._welcome_guests: list[str] = []
        self._lock = asyncio.Lock()
        self._play_remaining = 0.0
        self._full_song = False
        self._played_this_excerpt = 0.0
        self._resume_position: float | None = None
        self._gap_remaining = 0.0
        self._phase_start = 0.0
        self._paused_from = State.PLAYING
        self._prepared_track = False
        self._needs_pause = False
        self._next_probe = 0.0
        self._probe_seconds = 0.0
        self._closed = False
        self._transitioned_at = float("-inf")
        self._volume = media if isinstance(media, VolumeBackend) else None
        self._pause_snapshot = media if isinstance(media, PauseSnapshotBackend) else None
        self._base_volume: int | None = None
        self._fade_volume: int | None = None
        self._fading_in = False
        self._checkpoint_path = checkpoint_path
        self._recovery: RecoveryPoint | None = None
        self._recovered_track: str | None = None
        self._next_checkpoint = 0.0
        self._checkpoint_failed = False

    def load_checkpoint(self) -> None:
        if self._checkpoint_path is None:
            return
        try:
            saved = RoundCheckpoint.model_validate_json(self._checkpoint_path.read_bytes())
            current = None if saved.current is None else saved.history[saved.current]
            if current and current.round_number != saved.round_number:
                raise ValueError("Current song is from another round")
            if saved.recovery and (
                current is None or (saved.recovery.phase == State.PLAYING and saved.recovery.track_id != current.track.id)
            ):
                raise ValueError("The saved recovery point does not match the round history")
        except FileNotFoundError:
            return
        except (OSError, ValueError, IndexError) as exc:
            logger.warning("Could not load the saved round: %s", exc)
            return
        self.config = saved.config
        self._round = saved.round
        self._round_number = saved.round_number
        self.history = saved.history
        self._current_song = current
        self._song_number = current.number if current else 0
        self._recovery = saved.recovery
        if current:
            if current.outcome == "playing":
                current.outcome = "stopped"
            self.state = State.STOPPED

    def _save_checkpoint(self, *, force: bool = True) -> None:
        path = self._checkpoint_path
        now = self.clock()
        if path is None or (not force and now < self._next_checkpoint):
            return
        self._next_checkpoint = now + 2
        phase = self._paused_from if self.state == State.PAUSED else self.state
        if phase in {State.PLAYING, State.GAP} and self._recovered_track is None:
            status = self.status()
            if status.track and self._current_song and (
                phase == State.GAP or status.track.id == self._current_song.track.id
            ):
                self._recovery = RecoveryPoint(
                    phase=phase, track_id=status.track.id,
                    track_title=status.track.title,
                    position=status.position if self._resume_position is None else self._resume_position,
                    remaining=status.playback_remaining if phase == State.PLAYING else status.gap_remaining,
                    played=self._played_this_excerpt, prepared_track=self._prepared_track, full_song=self._full_song,
                )
        current = next((i for i, entry in enumerate(self.history) if entry is self._current_song), None)
        pending = None
        try:
            checkpoint = RoundCheckpoint(
                config=self.config, round=self._round, round_number=self._round_number,
                history=self.history, current=current, recovery=self._recovery,
            )
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
                pending = Path(file.name)
                file.write(checkpoint.model_dump_json())
            pending.replace(path)
            self._checkpoint_failed = False
        except (OSError, ValueError) as exc:
            if not self._checkpoint_failed:
                logger.warning("Could not save the round: %s", exc)
            self._checkpoint_failed = True
        finally:
            if pending:
                with suppress(OSError):
                    pending.unlink(missing_ok=True)

    async def _restore_round(self) -> None:
        point = self._recovery
        if point is None or self._current_song is None or self.state not in {State.STOPPED, State.ERROR}:
            raise Conflict("There is no interrupted round to restore.")
        status = await self._probe()
        if not status.track or status.track.id != point.track_id:
            raise Conflict("Select the saved song in Spotify before restoring this round.")
        if status.state == "playing":
            await self._pause_player()
            if not self.player or not self.player.track or self.player.track.id != point.track_id:
                raise Conflict("Spotify changed tracks. Select the saved song and try again.")
        self._needs_pause = True
        self._prepared_track = point.prepared_track
        self._played_this_excerpt = point.played
        self._full_song = point.full_song
        self._play_remaining = point.remaining if point.phase == State.PLAYING else 0
        self._gap_remaining = point.remaining if point.phase == State.GAP else 0
        self.entry = self._current_song if point.phase == State.PLAYING else None
        if self.entry:
            self.entry.outcome = "playing"
        self._freeze("host", point.phase, point.position)
        self._recovered_track = point.track_id
        self._phase_start = self.clock()
        self.last_error = None

    def status(self) -> Status:
        elapsed = self.clock() - self._phase_start
        return Status(
            state=self.state,
            player_available=self.player is not None,
            player_state=self.player.state if self.player else None,
            track=self.player.track if self.player else None,
            position=self.player.position if self.player else 0,
            playback_remaining=max(0, self._play_remaining - (elapsed if self.state == State.PLAYING else 0)),
            full_song=self._full_song,
            gap_remaining=max(0, self._gap_remaining - (elapsed if self.state == State.GAP else 0)),
            song_number=self._song_number,
            song_total=self._round.song_total if self._round else None,
            round_number=self._round_number,
            round_slot=self._round.slot if self._round else None,
            round_name=self._round.name if self._round else None,
            winning_pattern=self._round.pattern if self._round else None,
            config=self.config,
            pause_reason=self.pause_reason,
            paused_from=self._paused_from if self.state == State.PAUSED else None,
            last_error=self.last_error,
            history_count=len(self.history),
            viewer_revealed=self._viewer_revealed,
            bingo_confirmed=self._credits_started is not None,
            credits_display=self._visible_credits(),
            recovery_available=self._recovery is not None and self.state in {State.STOPPED, State.ERROR},
            recovery_track_title=self._recovery.track_title if self._recovery is not None else None,
        )

    def _visible_credits(self) -> CreditsDisplay:
        if self._credits_display == "rolling" and self._credits_started is not None:
            duration = CREDITS_INTRO_SECONDS + len(self._credits_songs) * CREDITS_SONG_SECONDS
            if self.clock() - self._credits_started >= duration:
                return "hidden"
        return self._credits_display

    def viewer_status(self) -> ViewerStatus:
        status = self.status()
        in_gap = status.state == State.GAP or status.paused_from == State.GAP
        track = self._current_song.track if self._viewer_revealed and self._current_song else None
        confirmed = self._credits_started is not None
        credits = None
        if status.credits_display == "rolling" and self._credits_started is not None:
            credits = ViewerCredits(
                elapsed=max(0, self.clock() - self._credits_started),
                seconds_per_song=CREDITS_SONG_SECONDS, intro_seconds=CREDITS_INTRO_SECONDS,
                intro_text=self._credits_intro, winner=self._credits_winner, songs=self._credits_songs,
            )
        welcome = None
        if self._welcome_started is not None:
            elapsed = max(0, self.clock() - self._welcome_started)
            if elapsed < len(self._welcome_guests) * 3:
                welcome = ViewerWelcome(elapsed=elapsed, seconds_per_guest=3, guests=self._welcome_guests)
        return ViewerStatus(
            state=status.state, round_number=status.round_number, song_number=status.song_number,
            song_total=status.song_total,
            winning_pattern=status.winning_pattern, playlist_title=status.round_name,
            remaining=status.gap_remaining if in_gap else status.playback_remaining,
            in_gap=in_gap, full_song=status.full_song,
            title=track.title if track else None, artist=track.artist if track else None,
            bingo_confirmed=confirmed, credits=credits, welcome=welcome,
            played_list=self._credits_songs if status.credits_display == "list" else None,
        )

    async def start_welcome(self, guests: list[str]) -> Status:
        async with self._lock:
            if self._closed:
                raise Conflict("The controller is shutting down.")
            if not guests:
                raise Conflict("Save at least one guest name before starting the welcome.")
            if self._visible_credits() != "hidden":
                raise Conflict("Close the bingo display before starting the welcome.")
            self._welcome_guests = list(guests)
            self._welcome_started = self.clock()
            return self.status()

    async def confirm_bingo(self, round_number: int, song_number: int, intro: str, winner: str = "") -> Status:
        async with self._lock:
            if (
                self.state != State.PAUSED or self.pause_reason != "bingo" or not song_number
                or (round_number, song_number) != (self._round_number, self._song_number)
            ):
                raise Conflict("Pause for bingo in the current round before confirming it.")
            try:
                await self._stop()
            except MediaError as exc:
                await self._fail(exc)
                raise MediaError(self.last_error) from exc
            self._viewer_revealed = False
            self._welcome_guests = []
            self._welcome_started = None
            self._credits_songs = [
                CreditSong(number=entry.number, title=entry.track.title, artist=entry.track.artist)
                for entry in self.history
                if entry.round_number == self._round_number and entry.played_seconds > 0
            ]
            self._credits_started = self.clock()
            self._credits_display = "rolling"
            self._credits_intro = intro
            self._credits_winner = winner.strip() or None
            self._save_checkpoint()
            return self.status()

    async def show_credits(
        self, display: Literal["list", "hidden"], round_number: int, song_number: int,
    ) -> Status:
        async with self._lock:
            if self._credits_started is None or (round_number, song_number) != (self._round_number, self._song_number):
                raise Conflict("Confirm bingo in the current round before changing the TV display.")
            self._credits_display = display
            if display == "list":
                self._welcome_started = None
                self._welcome_guests = []
            return self.status()

    def _clear_viewer_credits(self) -> None:
        self._credits_started = None
        self._credits_display = "hidden"
        self._credits_songs = []
        self._credits_intro = ""
        self._credits_winner = None

    async def reveal_to_viewers(self, reveal: bool, round_number: int, song_number: int) -> Status:
        async with self._lock:
            if self._credits_started is not None:
                raise Conflict("This round has ended.")
            if (round_number, song_number) != (self._round_number, self._song_number) or not song_number:
                raise Conflict("The song changed before the viewer update. Check the current song and try again.")
            self._viewer_revealed = reveal
            return self.status()

    def _spend_play_time(self, now: float, limit: float = float("inf")) -> None:
        spent = min(limit, max(0, now - self._phase_start))
        self._play_remaining = max(0, self._play_remaining - spent)
        self._phase_start = now
        if self.entry:
            self.entry.played_seconds += spent
            self._played_this_excerpt += spent

    def _finish(self, outcome: Outcome) -> None:
        if self.entry:
            logger.debug(
                "Round %d song %d finished: outcome=%s played=%.2fs",
                self.entry.round_number, self.entry.number, outcome, self.entry.played_seconds,
            )
            self.entry.outcome = outcome
            self.entry = None

    async def _probe(self) -> PlayerStatus:
        started = self.clock()
        self.player = await self.media.get_status()
        self._probe_seconds = self.clock() - started
        return self.player

    async def _wait_for_playback(self, playing: bool, *, retry_start: bool = False) -> PlayerStatus:
        deadline = time.monotonic() + 1.5
        while True:
            status = await self._probe()
            if (status.state == "playing") == playing:
                return status
            if time.monotonic() >= deadline:
                if playing and retry_start:
                    await self.media.play()
                    deadline = time.monotonic() + 1.5
                    retry_start = False
                    continue
                verb = "start" if playing else "pause"
                raise MediaError(f"The media player did not confirm that it could {verb}.")
            await asyncio.sleep(0.08)

    async def _pause_player(self) -> PlayerStatus:
        await self.media.pause()
        return await self._wait_for_playback(False)

    def _check_settings(self, config: Settings | None) -> None:
        if config and config.fade and self._volume is None:
            raise Conflict("The current player does not support fade transitions.")

    async def _set_fade(self, fraction: float) -> None:
        assert self._volume is not None
        if self._base_volume is None:
            self._base_volume = self._fade_volume = await self._volume.get_volume()
        target = round(self._base_volume * fraction)
        if self._fade_volume != target:
            self._fade_volume = None
            await self._volume.set_volume(target)
            self._fade_volume = target

    async def _restore_volume(self) -> None:
        self._fading_in = False
        if self._base_volume is not None:
            await self._set_fade(1)
            self._base_volume = self._fade_volume = None

    async def _update_fade(self, track_remaining: float) -> None:
        window = min(2, self.config.duration / 3)
        remaining = min(self._play_remaining, track_remaining)
        if remaining < window:
            self._fading_in = False
            await self._set_fade(remaining / window)
        elif self._fading_in:
            progress = self._played_this_excerpt / window
            if progress >= 1:
                await self._restore_volume()
            else:
                await self._set_fade(progress)
        elif self._base_volume is not None:
            # Extending the excerpt can move its end beyond the fade window.
            await self._restore_volume()

    @staticmethod
    def _track(status: PlayerStatus) -> Track:
        if status.track is None:
            raise MediaError("Select a playlist and start a track in the media player first.")
        return status.track

    async def _fail(self, exc: MediaError) -> None:
        phase = self.state
        if self.state == State.PLAYING:
            self._spend_play_time(self.clock())
        self._finish("error")
        self.state = State.ERROR
        self._confirmed_playlist = None
        self.last_error = str(exc)
        self.pause_reason = None
        self._play_remaining = self._gap_remaining = 0
        self._full_song = False
        self.player = None
        if self._needs_pause:
            try:
                await self._pause_player()
                self._needs_pause = False
            except MediaError as pause_error:
                self.last_error += f" Pause also failed: {pause_error}"
        try:
            await self._restore_volume()
        except MediaError as volume_error:
            self.last_error += f" Volume restoration also failed: {volume_error}"
        logger.warning(
            "Playback error in round %d at song %d (phase=%s, duration=%ds, gap=%ds): %r",
            self._round_number, self._song_number, phase, self.config.duration, self.config.gap_seconds,
            self.last_error,
        )

    async def _begin(
        self, status: PlayerStatus, position: float | None,
        new_round: Round | None = None,
        *, replay: HistoryEntry | None = None, song_number: int | None = None, reuse_playing: bool = False,
    ) -> None:
        track = self._track(status)
        full_song = replay is not None and self._full_song
        self._needs_pause = True
        if position is not None:
            position = min(position, max(0, track.duration - 1))
        at_target = position is None or abs(status.position - position) <= 0.75
        if reuse_playing and at_target and status.state == "playing":
            playing = status
        else:
            if position is not None and not (reuse_playing and at_target):
                if status.state == "playing":
                    paused = await self._pause_player()
                    if self._track(paused).id != track.id:
                        raise MediaError("The selected track changed while preparing playback. Start again.")
                await self.media.seek(position)
            await self.media.play()
            playing = await self._wait_for_playback(True, retry_start=reuse_playing)
        await self._confirm_position(playing, track.id, position)
        self._recovered_track = None
        if new_round is not None:
            previous = self._round
            self._new_round(new_round)
            if previous and (previous.slot, previous.playlist) != (new_round.slot, new_round.playlist):
                logger.info(
                    "Round %d playlist switched: %r (slot %d) -> %r (slot %d)",
                    self._round_number, previous.name, previous.slot, new_round.name, new_round.slot,
                )
            else:
                logger.info(
                    "Round %d playlist started: %r (slot %d)", self._round_number, new_round.name, new_round.slot,
                )
        self._clear_viewer_credits()
        if replay is None:
            self._song_number = song_number if song_number is not None else self._song_number + 1
            self._viewer_revealed = False
            replay = next(
                (entry for entry in reversed(self.history)
                 if (entry.round_number, entry.number, entry.track.id) == (self._round_number, self._song_number, track.id)),
                None,
            )
        if replay is None:
            self.entry = HistoryEntry(
                self._song_number, track, datetime.now(timezone.utc), self._round_number,
                self._round.name if self._round else None,
            )
            self.history.append(self.entry)
        else:
            self.entry = replay
            replay.outcome = "playing"
        self._current_song = self.entry
        self._played_this_excerpt = 0.0
        self._resume_position = None
        self._full_song = full_song
        self._play_remaining = (
            max(0, track.duration - self.player.position) if full_song and self.player else self.config.duration
        )
        self._gap_remaining = 0
        self._prepared_track = False
        self._phase_start = self.clock()
        self.state = State.PLAYING
        self.pause_reason = None
        logger.info(
            "Round %d song %d %s: %r — %r (duration=%ds, gap=%ds, fade=%s)",
            self._round_number, self._song_number, "restarted" if replay else "started",
            track.title, track.artist, self.config.duration, self.config.gap_seconds, self.config.fade,
        )

    async def _confirm_position(
        self, playing: PlayerStatus, track_id: str, position: float | None, tolerance: float = 2,
        *, require_playing: bool = True,
    ) -> None:
        deadline = time.monotonic() + 1
        while True:
            if self._track(playing).id != track_id:
                raise MediaError("The selected track changed during playback. Start again.")
            if (playing.state == "playing") == require_playing and (
                position is None or position - tolerance <= playing.position <= position + 2
            ):
                return
            if time.monotonic() >= deadline:
                raise MediaError("The media player did not confirm the seek. Check the playback device.")
            await asyncio.sleep(0.08)
            playing = await self._probe()

    def _new_round(self, round_info: Round | None) -> None:
        if self._song_number:
            self._round_number += 1
        self._song_number = 0
        self._current_song = None
        self._recovery = None
        self._round = round_info
        self._viewer_revealed = False
        self._clear_viewer_credits()

    def _offset(self) -> int:
        return self.config.offset if self.config.start_mode == "offset" else 0

    @staticmethod
    def _replaced(before: PlayerStatus, after: PlayerStatus, elapsed: float = 0) -> bool:
        if after.track is None:
            return False
        if before.track is None or before.track.id != after.track.id:
            return True
        # A duplicate can retain the same ID at a natural track boundary.
        return (
            before.position + elapsed >= before.track.duration - 0.35
            and after.position <= 2
            and before.position - after.position > 0.5
        )

    async def _move(self, direction: str, before: PlayerStatus) -> PlayerStatus:
        self._needs_pause = True
        await self._enable_shuffle()
        if direction == "next":
            await self.media.next_track()
        else:
            # Some players interpret Previous from inside a song as Restart.
            # Confirm zero first so a restart cannot look like a track change.
            before = await self._pause_player()
            track = self._track(before)
            if before.position > 0.5:
                await self.media.seek(0)
                deadline = time.monotonic() + 1.5
                while True:
                    before = await self._probe()
                    if self._track(before).id != track.id:
                        raise MediaError("The selected track changed while preparing Previous.")
                    if before.position <= 0.5:
                        break
                    if time.monotonic() >= deadline:
                        raise MediaError("Could not seek to the beginning before going to the previous track.")
                    await asyncio.sleep(0.08)
            await self.media.previous_track()
        deadline = time.monotonic() + 3
        restart_at: float | None = None
        while True:
            after = await self._probe()
            now = time.monotonic()
            if after.track and (before.track is None or before.track.id != after.track.id):
                return after
            # A duplicate may have the same ID. Give Spotify time to report a
            # different ID before trusting a return to the very beginning.
            if after.track and before.position - after.position > 0.5 and after.position <= 0.75:
                restart_at = restart_at if restart_at is not None else now
            if restart_at is not None and (not after.track or after.position > now - restart_at + 1):
                restart_at = None
            if now >= deadline:
                if restart_at is not None:
                    return after
                if direction == "previous" and after.track and before.track and after.track.id == before.track.id:
                    return after
                raise MediaError("Could not confirm a track change. Check the playlist in the player.")
            await asyncio.sleep(0.12)

    def _enter_gap(self, prepared: bool) -> None:
        self._prepared_track = prepared
        self._play_remaining = 0
        self._full_song = False
        self._gap_remaining = self.config.gap_seconds
        self._phase_start = self.clock()
        self.state = State.GAP
        logger.debug("Round %d gap after song %d: %ds", self._round_number, self._song_number, self.config.gap_seconds)

    async def _advance(self, status: PlayerStatus) -> None:
        started = self.clock()
        self.state = State.TRANSITIONING
        if self.config.fade:
            await self._set_fade(0)
        if not self._prepared_track:
            status = await self._move("next", status)
        await self._begin(status, self._offset(), reuse_playing=True)
        self._fading_in = self.config.fade
        self._transitioned_at = self.clock()
        logger.debug(
            "Round %d song %d: track transition took %.2fs after the configured gap",
            self._round_number, self._song_number, self._transitioned_at - started,
        )

    def _can_pause_at_deadline(self, status: PlayerStatus | None, now: float) -> bool:
        return bool(
            self._pause_snapshot and self.state == State.PLAYING and not self._full_song
            and status and status.state == "playing" and status.track and self.entry
            and status.track.id == self.entry.track.id
            and status.position + max(self._play_remaining, now - self._phase_start) + 1 < status.track.duration
        )

    async def _end_excerpt(self, before: PlayerStatus) -> None:
        requested = self.clock()
        prior_state = before.state
        if self._pause_snapshot is None:
            paused = await self._pause_player()
        else:
            prior_state, paused = await self._pause_snapshot.pause_and_get_status()
            self.player = paused
            if paused.state == "playing":
                paused = await self._wait_for_playback(False)
        if paused.track is None:
            raise MediaError("Playback ended in the media player.")
        confirmed = self.clock()
        elapsed = confirmed - self._phase_start
        changed = self._replaced(before, paused, elapsed)
        track_remaining = self._track(before).duration - before.position
        limit = track_remaining if changed else paused.position - before.position
        self._spend_play_time(confirmed, max(0, limit))
        if prior_state != "playing" and not changed:
            self._freeze("spotify", State.PLAYING, max(before.position, paused.position))
            await self._restore_volume()
            return
        external_change = changed and elapsed < track_remaining - 0.35
        if external_change:
            self._confirmed_playlist = None
        self._finish("changed" if external_change else "completed")
        logger.debug("Spotify pause snapshot took %.2fs", confirmed - requested)
        self._enter_gap(changed)

    async def _update_playing(self, before: PlayerStatus, status: PlayerStatus) -> None:
        track = self._track(before)
        now = self.clock()
        elapsed = now - self._phase_start
        changed = self._replaced(before, status, elapsed)
        near_end = elapsed >= max(0, track.duration - before.position - 0.35)
        if changed:
            if not near_end:
                self._confirmed_playlist = None
            if status.state == "playing":
                status = await self._pause_player()
            self._spend_play_time(now, track.duration - before.position)
            self._finish("completed" if near_end else "changed")
            self._enter_gap(True)
        elif status.state == "stopped" and near_end:
            self._spend_play_time(now, track.duration - before.position)
            self._finish("completed")
            raise MediaError("Playback ended in the media player. Select a track to start again.")
        elif status.track is None:
            raise MediaError("The media player lost the current track.")
        elif status.state != "playing":
            self._spend_play_time(now, max(0, status.position - before.position))
            self._freeze("spotify", State.PLAYING, max(before.position, status.position))
            await self._restore_volume()
        else:
            self._spend_play_time(now)
            if self._full_song:
                self._play_remaining = max(0, track.duration - status.position)
            elif self._play_remaining <= 0:
                await self._end_excerpt(status)
            elif self.config.fade:
                await self._update_fade(max(0, track.duration - status.position))

    async def _update_gap(self, status: PlayerStatus, before: PlayerStatus | None) -> PlayerStatus:
        if status.state == "playing":
            status = await self._pause_player()
        if before and self._replaced(before, status):
            self._prepared_track = True
        return status

    async def tick(self) -> None:
        async with self._lock:
            if self._closed or self.state == State.ERROR:
                return
            active = self.state in {State.PLAYING, State.GAP, State.PAUSED}
            before_state = (self.state, self._song_number, self._paused_from, self._prepared_track)
            try:
                now = self.clock()
                if self.state in {State.IDLE, State.STOPPED} and now < self._next_probe:
                    return
                self._next_probe = now + 2
                before = self.player
                if before and self._can_pause_at_deadline(before, now) and now - self._phase_start >= self._play_remaining:
                    await self._end_excerpt(before)
                    status = self.player or before
                else:
                    status = await self._probe()
                    if self.state == State.PLAYING and before:
                        await self._update_playing(before, status)
                if self.state == State.GAP:
                    status = await self._update_gap(self.player or status, before)
                    if self.status().gap_remaining <= 0:
                        await self._advance(status)
                elif self.state == State.PAUSED:
                    await self._keep_paused(before, status)
                self.last_error = None
            except MediaError as exc:
                if self.state in {State.IDLE, State.STOPPED}:
                    self.player = None
                    self.last_error = str(exc)
                else:
                    await self._fail(exc)
            finally:
                if active:
                    changed = before_state != (self.state, self._song_number, self._paused_from, self._prepared_track)
                    if changed or self.state in {State.PLAYING, State.GAP}:
                        self._save_checkpoint(force=changed)

    async def run(self, interval: float = 0.35) -> None:
        while not self._closed:
            await self.tick()
            status = self.status()
            delay = interval
            if status.state in {State.PLAYING, State.GAP} and not status.full_song:
                remaining = status.playback_remaining if status.state == State.PLAYING else status.gap_remaining
                delay = min(interval, max(0.01, remaining))
                if (
                    not self.config.fade and remaining <= interval + min(self._probe_seconds, 1)
                    and self._can_pause_at_deadline(self.player, self.clock())
                ):
                    delay = max(0.01, remaining)
            await asyncio.sleep(delay)

    def _freeze(
        self, reason: Literal["host", "bingo", "spotify"], phase: State, position: float | None = None,
    ) -> None:
        self._paused_from = phase
        self._resume_position = None
        if phase == State.PLAYING and position is not None and self.player and self.player.track:
            self._resume_position = min(position, max(0, self.player.track.duration - 0.1))
            if self._full_song:
                self._play_remaining = self.player.track.duration - self._resume_position
        self.pause_reason = reason
        self.state = State.PAUSED

    async def _keep_paused(
        self, before: PlayerStatus | None, status: PlayerStatus,
    ) -> PlayerStatus:
        if self._recovered_track is not None:
            return status
        status = await self._update_gap(status, before)
        if self.entry and status.track and (self._prepared_track or status.track.id != self.entry.track.id):
            self._finish("changed")
            self._prepared_track = True
            self._play_remaining = 0
            self._gap_remaining = 0
            self._full_song = False
            self._paused_from = State.GAP
        return status

    async def settings(self, config: Settings, *, playlist_scope: tuple[int, str] | None = None) -> Status:
        async with self._lock:
            if self._closed:
                raise Conflict("The controller is shutting down.")
            self._check_settings(config)
            if playlist_scope is not None and (
                not self._round or (self._round.slot, self._round.playlist) != playlist_scope
            ):
                return self.status()
            phase = self._paused_from if self.state == State.PAUSED else self.state
            if phase == State.PLAYING and self.entry and not self._full_song:
                self._play_remaining = config.duration - self._played_this_excerpt
            elif phase == State.GAP:
                self._gap_remaining += config.gap_seconds - self.config.gap_seconds
            if not config.fade:
                try:
                    await self._restore_volume()
                except MediaError as exc:
                    await self._fail(exc)
                    raise MediaError(self.last_error) from exc
            self.config = config
            self._save_checkpoint()
            return self.status()

    async def clear(self) -> None:
        async with self._lock:
            if self.state not in {State.IDLE, State.STOPPED, State.ERROR}:
                raise Conflict("Stop the session before clearing history.")
            self.history.clear()
            self._round_number = 1
            self._song_number = 0
            self._current_song = None
            self._round = None
            self._confirmed_playlist = None
            self._viewer_revealed = False
            self._clear_viewer_credits()
            self._recovery = None
            self._save_checkpoint()

    async def update_song_total(self, slot: int, playlist: str, total: int | None) -> None:
        async with self._lock:
            if self._round and (self._round.slot, self._round.playlist) == (slot, playlist):
                self._round = replace(self._round, song_total=total)
                self._save_checkpoint()

    async def show_playlist(self, playlist: str) -> None:
        async with self._lock:
            self._check_playlist_ready()
            assert isinstance(self.media, PlaylistBackend)
            await self.media.show_playlist(playlist)

    def can_test_track_change(self) -> bool:
        return (
            self.state in {State.IDLE, State.STOPPED} and self._recovery is None and not self._closed
            and self.player is not None and self.player.state != "playing" and self.player.track is not None
        )

    async def test_track_change(self) -> Track:
        async with self._lock:
            if not self.can_test_track_change():
                raise Conflict("Stop the round and pause Spotify before testing a track change.")
            before = await self._probe()
            if before.state == "playing":
                raise Conflict("Pause Spotify before testing a track change.")
            self._track(before)
            try:
                await self._move("next", before)
            finally:
                paused = await self._pause_player()
                self._needs_pause = False
            track = self._track(paused)
            if before.track and track.id == before.track.id:
                raise MediaError("Spotify did not confirm a different track.")
            self._confirmed_playlist = None
            return track

    def _check_playlist_ready(self, *, allow_active: bool = False) -> None:
        if self._closed:
            raise Conflict("The controller is shutting down.")
        if not isinstance(self.media, PlaylistBackend):
            raise Conflict("This media player does not support Spotify playlist links.")
        if not allow_active and self.state not in {State.IDLE, State.STOPPED, State.ERROR}:
            raise Conflict("Stop the session before changing playlists.")

    async def start_playlist(
        self, round_info: Round,
        config: Settings | None, *, use_current: bool = False, expected_round: int | None = None,
    ) -> Status:
        async with self._lock:
            self._check_playlist_ready(allow_active=expected_round is not None)
            self._check_settings(config)
            active = self.state in {State.PLAYING, State.PAUSED, State.GAP}
            if expected_round is not None:
                if expected_round != self._round_number:
                    raise Conflict("The active round changed. Check the selected playlist and try again.")
                if active and self._round and self._round.slot == round_info.slot:
                    raise Conflict("Use Reset playlist to restart the active playlist.")
            assert isinstance(self.media, PlaylistBackend)
            try:
                if use_current:
                    await self._start(config, round_info)
                    self._save_checkpoint()
                    return self.status()
                if active:
                    prior_recovery = self._recovery
                    await self._stop()
                    self._recovery = prior_recovery
                else:
                    await self._restore_volume()
                known_track = None
                if (
                    self._confirmed_playlist == round_info.playlist and self._current_song
                ):
                    known_track = self._current_song.track.id
                self._confirmed_playlist = None
                logger.debug("Requesting shuffled playlist %r (slot %d)", round_info.name, round_info.slot)
                status = await self._play_playlist(round_info.playlist, known_track)
                if config is not None:
                    self.config = config
                await self._begin(status, self._offset(), round_info, reuse_playing=True)
                self._confirmed_playlist = round_info.playlist
                self.last_error = None
                self._save_checkpoint()
                return self.status()
            except MediaError as exc:
                await self._fail(exc)
                self._save_checkpoint()
                raise MediaError(self.last_error) from exc

    async def _enable_shuffle(self) -> None:
        if isinstance(self.media, PlaylistBackend):
            await self.media.enable_shuffle()

    async def _play_playlist(self, playlist: str, known_track: str | None) -> PlayerStatus:
        assert isinstance(self.media, PlaylistBackend)
        self.state = State.TRANSITIONING
        previous = await self._pause_player()
        previous_id = previous.track.id if previous.track else None
        self._needs_pause = True
        paused = previous
        for _ in range(2):
            await self.media.play_playlist(playlist)
            deadline = time.monotonic() + 2.25
            while True:
                status = await self._probe()
                if status.track and status.track.id != previous_id:
                    if status.state != "playing":
                        await self.media.play()
                        status = await self._wait_for_playback(True, retry_start=True)
                    if status.track and status.track.id != previous_id:
                        await self.media.enable_shuffle()
                        return status
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(0.12)
            paused = await self._pause_player()
        if known_track and known_track == previous_id and paused.track and paused.track.id == known_track:
            logger.debug("Spotify retained the same track in the current playlist; advancing once")
            return await self._move("next", paused)
        raise MediaError("Spotify did not confirm a new song for the selected playlist. Playback is paused.")

    async def reset_playlist(
        self, round_info: Round, expected_round: int, config: Settings | None = None,
    ) -> Status:
        async with self._lock:
            if self._closed or not isinstance(self.media, PlaylistBackend):
                raise Conflict("Playlist reset is unavailable.")
            self._check_settings(config)
            if expected_round != self._round_number:
                raise Conflict("The round changed after confirmation. Check the selected playlist and try again.")
            active = self.state in {State.PLAYING, State.PAUSED, State.GAP}
            if active and (
                not self._round or self._round.slot != round_info.slot
                or self._round.playlist != round_info.playlist
            ):
                raise Conflict("Stop the current round before resetting a different playlist.")
            try:
                await self._stop()
                if config is not None:
                    self.config = config
                self._new_round(round_info)
                self.state = State.STOPPED
                self._save_checkpoint()
                return self.status()
            except MediaError as exc:
                await self._fail(exc)
                raise MediaError(self.last_error) from exc

    async def _start(
        self, config: Settings | None, new_round: Round | None = None,
    ) -> None:
        if self.state not in {State.IDLE, State.STOPPED, State.ERROR}:
            raise Conflict("A session is already active.")
        self._check_settings(config)
        if self.state == State.STOPPED and self._recovery is not None and new_round is None:
            self._new_round(None)
            self._recovery = None
        self._confirmed_playlist = None
        await self._restore_volume()
        status = await self._probe()
        self._track(status)
        await self._enable_shuffle()
        if config is not None:
            self.config = config
        await self._begin(
            status, None if self.config.start_mode == "continue" else self._offset(), new_round,
        )
        self.last_error = None

    async def _pause(self, reason: Literal["host", "bingo"]) -> None:
        if self.state == State.PAUSED:
            self.pause_reason = reason
            return
        if self.state not in {State.PLAYING, State.GAP}:
            raise Conflict("Start a session before pausing.")
        phase = self.state
        before = self.player
        requested_at = self.clock()
        status = await self._pause_player()
        resume_position = status.position
        if phase == State.PLAYING:
            changed = before and self._replaced(before, status, self.clock() - self._phase_start)
            if before and not changed:
                resume_position = max(
                    status.position, before.position + max(0, requested_at - self._phase_start),
                )
            self._spend_play_time(requested_at)
            if changed:
                self._finish("changed")
                self._enter_gap(True)
                phase = State.GAP
        else:
            self._gap_remaining -= max(0, requested_at - self._phase_start)
            await self._update_gap(status, before)
        self._freeze(reason, phase, resume_position)
        await self._restore_volume()

    async def _resume(self) -> None:
        if self.state != State.PAUSED:
            raise Conflict("The session is not paused.")
        before = self.player
        status = await self._keep_paused(before, await self._probe())
        if self._recovered_track is not None:
            if not status.track or status.track.id != self._recovered_track:
                raise Conflict("Select the saved song in Spotify before resuming this round.")
            if status.state == "playing":
                status = await self._pause_player()
            target = self._resume_position
            if not status.track or status.track.id != self._recovered_track:
                raise Conflict("Spotify changed tracks. Select the saved song and try again.")
            if target is not None and abs(status.position - target) > 0.5:
                await self.media.seek(target)
                await self._confirm_position(
                    await self._probe(), status.track.id, target, tolerance=0.75, require_playing=False,
                )
            self._recovered_track = None
            status = self.player or status
        track = self._track(status)
        if self._paused_from == State.GAP:
            self.state = State.GAP
        elif self._play_remaining <= 0 and not self._full_song:
            self._finish("completed")
            self._enter_gap(self._prepared_track)
        else:
            await self.media.play()
            playing = await self._wait_for_playback(True)
            if self._track(playing).id != track.id:
                raise MediaError("The selected track changed while resuming playback. Start again.")
            target = self._resume_position
            if target is not None and not target - 0.75 <= playing.position <= target + 2:
                await asyncio.sleep(0.12)
                playing = await self._probe()
                if self._track(playing).id != track.id:
                    raise MediaError("The selected track changed while resuming playback. Start again.")
                if not target - 0.75 <= playing.position <= target + 2:
                    await self.media.seek(target)
            await self._confirm_position(playing, track.id, target, tolerance=0.75)
            if self._full_song and self.player:
                self._play_remaining = max(0, track.duration - self.player.position)
            self.state = State.PLAYING
        self._phase_start = self.clock()
        self._resume_position = None
        self.pause_reason = None

    async def _stop(self) -> None:
        if self._needs_pause:
            await self._pause_player()
            self._needs_pause = False
        await self._restore_volume()
        if self.state == State.PLAYING:
            self._spend_play_time(self.clock())
        self._finish("stopped")
        self.state = State.STOPPED
        self._resume_position = None
        self._gap_remaining = self._play_remaining = 0
        self._full_song = False
        self.pause_reason = self.last_error = None
        self._recovery = None
        self._recovered_track = None

    async def _play_full_song(self) -> None:
        phase = self._paused_from if self.state == State.PAUSED else self.state
        if phase != State.PLAYING or not self.entry or not self.player or not self.player.track:
            raise Conflict("Play or pause a song before extending it.")
        if self.player.track.id != self.entry.track.id:
            raise Conflict("The player has moved to a different song.")
        await self._restore_volume()
        position = self._resume_position if self._resume_position is not None else self.player.position
        self._play_remaining = max(0, self.player.track.duration - position)
        self._full_song = True

    async def _restore_after_previous(self, original: PlayerStatus, status: PlayerStatus, phase: State) -> None:
        track = self._track(original)
        if status.state == "playing":
            status = await self._pause_player()
        if self._track(status).id != track.id:
            raise MediaError("The selected track changed before Previous could be restored.")
        if abs(status.position - original.position) > 0.5:
            await self.media.seek(original.position)
        if phase == State.PLAYING:
            await self.media.play()
            playing = await self._wait_for_playback(True)
            await self._confirm_position(playing, track.id, original.position)
        else:
            if self._track(await self._probe()).id != track.id:
                raise MediaError("The selected track changed before Previous could be restored.")
        self._phase_start = self.clock()
        self.state = phase

    async def _manual(self, action: str) -> None:
        if self.state not in {State.PLAYING, State.GAP, State.PAUSED}:
            raise Conflict("Start a session before changing songs.")
        if self._recovered_track is not None:
            raise Conflict("Resume the saved round before changing songs.")
        if self.clock() - self._transitioned_at < 0.75:
            raise Conflict("A track change just completed. Try again in a moment.")
        await self._restore_volume()
        before = self.player
        status = await self._probe()
        track = self._track(status)
        if action == "restart":
            replay = self._current_song
            if replay is None or replay.track.id != track.id or self._prepared_track:
                raise Conflict("The player has already moved to a different song.")
            if self.state == State.PLAYING:
                self._spend_play_time(self.clock())
            self.state = State.TRANSITIONING
            await self._begin(status, 0, replay=replay)
            self._transitioned_at = self.clock()
            return
        prepared = self._prepared_track or (before is not None and self._replaced(before, status))
        if action == "previous" and self._song_number <= 1 and not prepared:
            raise Conflict("The round is already at its first song.")
        phase = self.state
        if phase == State.PLAYING:
            self._spend_play_time(self.clock())
        elif phase == State.GAP and action == "previous":
            self._gap_remaining = self.status().gap_remaining
        if action != "previous":
            self._finish("skipped")
        self.state = State.TRANSITIONING
        song_number = None
        if action == "previous":
            original = status
            status = await self._move(action, original)
            if self._track(status).id == track.id:
                await self._restore_after_previous(original, status, phase)
                raise Conflict("Spotify stayed on the current song. The round is still active.")
            self._finish("skipped")
            song_number = self._song_number if prepared else self._song_number - 1
        elif not prepared:
            status = await self._move(action, status)
        await self._begin(status, self._offset(), song_number=song_number, reuse_playing=True)
        self._transitioned_at = self.clock()

    async def command(self, action: str, config: Settings | None = None, *, expected_round: int | None = None) -> Status:
        async with self._lock:
            if self._closed:
                raise Conflict("The controller is shutting down.")
            if expected_round is not None and expected_round != self._round_number:
                raise Conflict("The round has changed.")
            try:
                match action:
                    case "start":
                        await self._start(config)
                    case "pause":
                        await self._pause("host")
                    case "bingo":
                        await self._pause("bingo")
                    case "resume":
                        await self._resume()
                    case "restore":
                        await self._restore_round()
                    case "full-song":
                        await self._play_full_song()
                    case "stop":
                        await self._stop()
                    case "next" | "previous" | "restart":
                        await self._manual(action)
                    case _:
                        raise ValueError(f"Unknown controller action: {action}")
            except MediaError as exc:
                await self._fail(exc)
                self._save_checkpoint()
                raise MediaError(self.last_error) from exc
            self._save_checkpoint()
            return self.status()

    async def shutdown(self) -> None:
        async with self._lock:
            self._closed = True
            with suppress(MediaError):
                try:
                    if self._checkpoint_path is not None:
                        if self.state in {State.PLAYING, State.GAP}:
                            await self._pause("host")
                        elif self._needs_pause and self.state in {State.STOPPED, State.IDLE}:
                            await self._pause_player()
                        if self._current_song is not None or self.history:
                            self._save_checkpoint()
                        await self._restore_volume()
                    else:
                        await self._stop()
                except MediaError as exc:
                    await self._fail(exc)
                    self._save_checkpoint()
                    raise
