"""Media backend contract. All public time values are in seconds."""

import asyncio
from dataclasses import dataclass
import math
import re
from pathlib import Path
import sys
import time
from typing import Callable, Literal, Protocol, runtime_checkable

PlayerState = Literal["playing", "paused", "stopped"]


class MediaError(RuntimeError):
    pass


@dataclass(frozen=True)
class Track:
    id: str
    title: str
    artist: str
    duration: float


@dataclass(frozen=True)
class PlayerStatus:
    state: PlayerState
    track: Track | None = None
    position: float = 0.0


class MediaBackend(Protocol):
    async def get_status(self) -> PlayerStatus: ...
    async def play(self) -> None: ...
    async def pause(self) -> None: ...
    async def next_track(self) -> None: ...
    async def previous_track(self) -> None: ...
    async def seek(self, position: float) -> None: ...


@runtime_checkable
class PlaylistBackend(MediaBackend, Protocol):
    async def enable_shuffle(self) -> None: ...
    async def play_playlist(self, playlist: str) -> None: ...
    async def show_playlist(self, playlist: str) -> None: ...


@runtime_checkable
class VolumeBackend(Protocol):
    async def get_volume(self) -> int: ...
    async def set_volume(self, volume: int) -> None: ...


@runtime_checkable
class PauseSnapshotBackend(Protocol):
    async def pause_and_get_status(self) -> tuple[PlayerState, PlayerStatus]: ...


class SpotifyAppleScriptBackend:
    _HEADER = '''if application id "com.spotify.client" is not running then
    error "Open Spotify and select a track first." number 1001
end if
tell application id "com.spotify.client"
with timeout of 3 seconds
'''
    _STATUS = '''set playbackState to player state as text
try
    set t to current track
    set trackID to id of t as text
    set trackName to name of t as text
    set trackArtist to artist of t as text
    set trackDuration to duration of t as text
    set trackPosition to player position as text
on error messageText number errorNumber
    if errorNumber is -1728 or errorNumber is -1700 then return replyPrefix & playbackState
    error messageText number errorNumber
end try
set separator to ASCII character 30
return replyPrefix & playbackState & separator & trackID & separator & trackName & separator & trackArtist & separator & trackDuration & separator & trackPosition'''

    def __init__(self, timeout: float = 4.0):
        self.timeout = timeout
        self._commands = asyncio.Lock()

    async def _run(self, command: str) -> str:
        if sys.platform != "darwin" or not Path("/usr/bin/osascript").is_file():
            raise MediaError("Spotify AppleScript control requires macOS and osascript.")
        script = self._HEADER + command + "\nend timeout\nend tell"
        async with self._commands:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "/usr/bin/osascript", "-e", script,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
            except OSError as exc:
                raise MediaError(f"Could not run osascript: {exc}") from exc
            try:
                out, err = await asyncio.wait_for(proc.communicate(), self.timeout)
            except (TimeoutError, asyncio.CancelledError) as exc:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                await proc.communicate()
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise MediaError("Spotify did not respond before the AppleScript timeout.") from exc
            if proc.returncode:
                detail = err.decode("utf-8", errors="replace").strip()
                if "(-1743)" in detail or "(-10004)" in detail:
                    raise MediaError(
                        "Allow the launching terminal to control Spotify in System Settings → "
                        "Privacy & Security → Automation."
                    )
                if "(-1712)" in detail:
                    raise MediaError("Spotify did not respond before the AppleScript timeout.")
                raise MediaError(detail or "Spotify AppleScript command failed.")
            return out.decode("utf-8", errors="replace").removesuffix("\n")

    async def enable_shuffle(self) -> None:
        await self._run("if not shuffling then set shuffling to true")

    async def play_playlist(self, playlist: str) -> None:
        if not re.fullmatch(r"spotify:playlist:[A-Za-z0-9]{22}", playlist):
            raise MediaError("Invalid Spotify playlist link.")
        await self._run(
            'set shuffling to true\nset repeating to false\n'
            f'play track "" in context "{playlist}"'
        )

    async def show_playlist(self, playlist: str) -> None:
        if not re.fullmatch(r"spotify:playlist:[A-Za-z0-9]{22}", playlist):
            raise MediaError("Invalid Spotify playlist link.")
        async with self._commands:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "/usr/bin/open", "-b", "com.spotify.client", playlist,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    code = await asyncio.wait_for(proc.wait(), self.timeout)
                except (TimeoutError, asyncio.CancelledError):
                    if proc.returncode is None:
                        try:
                            proc.kill()
                        except ProcessLookupError:
                            pass
                    await proc.wait()
                    raise
            except (TimeoutError, OSError) as exc:
                raise MediaError("Could not open the playlist in Spotify on the Mac.") from exc
        if code:
            raise MediaError("Could not open the playlist in Spotify on the Mac.")

    @staticmethod
    def parse_status(raw: str) -> PlayerStatus:
        fields = raw.split("\x1e")
        state = fields[0].strip()
        if state not in {"playing", "paused", "stopped"} or len(fields) not in {1, 6}:
            raise MediaError("Spotify returned an unexpected playback status.")
        if len(fields) == 1:
            if state == "playing":
                raise MediaError("Spotify is playing without usable track information.")
            return PlayerStatus(state)
        _, track_id, title, artist, duration, position = fields
        if not track_id.startswith(("spotify:track:", "spotify:local:", "spotify:episode:")):
            raise MediaError("Spotify has no supported track selected. Let ads finish in Spotify.")
        try:
            seconds = int(duration) / 1000
            at = float(position.replace(",", "."))
            if seconds <= 0 or not math.isfinite(at) or at < 0:
                raise ValueError
        except (ValueError, OverflowError) as exc:
            raise MediaError("Spotify returned invalid track timing.") from exc
        return PlayerStatus(state, Track(track_id, title, artist, seconds), min(seconds, at))

    async def get_status(self) -> PlayerStatus:
        return self.parse_status(await self._run('set replyPrefix to ""\n' + self._STATUS))

    async def play(self) -> None:
        await self._run("play")

    async def pause(self) -> None:
        await self._run("pause")

    async def pause_and_get_status(self) -> tuple[PlayerState, PlayerStatus]:
        raw = await self._run(
            'set priorState to player state as text\n'
            'if priorState is "playing" then pause\n'
            'set replyPrefix to priorState & (ASCII character 31)\n'
            + self._STATUS
        )
        prior, separator, after = raw.partition("\x1f")
        if not separator or prior not in {"playing", "paused", "stopped"}:
            raise MediaError("Spotify returned an unexpected pause snapshot.")
        return prior, self.parse_status(after)

    async def next_track(self) -> None:
        await self._run("next track")

    async def previous_track(self) -> None:
        await self._run("previous track")

    async def seek(self, position: float) -> None:
        if not math.isfinite(position) or position < 0:
            raise MediaError("Seek position must be a finite, nonnegative number.")
        # AppleScript accepts a numeric literal rather than interpolated source text.
        await self._run(f"set player position to {position:.3f}")

    async def get_volume(self) -> int:
        value = await self._run("get sound volume")
        try:
            volume = int(value)
        except ValueError as exc:
            raise MediaError("Spotify returned an invalid volume.") from exc
        if not 0 <= volume <= 100:
            raise MediaError("Spotify returned an invalid volume.")
        return volume

    async def set_volume(self, volume: int) -> None:
        if type(volume) is not int or not 0 <= volume <= 100:
            raise MediaError("Volume must be an integer from 0 to 100.")
        await self._run(f"set sound volume to {volume}")


class MockMediaBackend:
    def __init__(
        self,
        tracks: list[Track] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.tracks = tracks if tracks is not None else [
            Track("mock:1", "Midnight Drive", "Demo Artist", 184),
            Track("mock:2", "Open Window", "The Demo Band", 142),
            Track("mock:3", "Last Train Home", "Demo Artist", 213),
        ]
        self.clock = clock
        self.index = 0
        self.position = 0.0
        self.state: PlayerState = "paused"
        self.shuffle = False
        self.volume = 100
        self.updated = clock()

    async def get_status(self) -> PlayerStatus:
        now = self.clock()
        if not self.tracks:
            return PlayerStatus("stopped")
        if self.state == "playing":
            self.position += now - self.updated
            while self.position >= self.tracks[self.index].duration:
                self.position -= self.tracks[self.index].duration
                self.index = (self.index + 1) % len(self.tracks)
        self.updated = now
        return PlayerStatus(self.state, self.tracks[self.index], self.position)

    async def play(self) -> None:
        await self.get_status()
        if not self.tracks:
            raise MediaError("No demo tracks are available.")
        self.state = "playing"

    async def pause(self) -> None:
        await self.get_status()
        self.state = "paused"

    async def next_track(self) -> None:
        await self.get_status()
        self.index = (self.index + 1) % len(self.tracks)
        self.position = 0.0
        self.state = "playing"

    async def previous_track(self) -> None:
        await self.get_status()
        self.index = (self.index - 1) % len(self.tracks)
        self.position = 0.0
        self.state = "playing"

    async def seek(self, position: float) -> None:
        status = await self.get_status()
        if status.track is None:
            raise MediaError("No track to seek.")
        self.position = min(status.track.duration, max(0.0, position))

    async def enable_shuffle(self) -> None:
        self.shuffle = True

    async def get_volume(self) -> int:
        return self.volume

    async def set_volume(self, volume: int) -> None:
        self.volume = volume

    async def play_playlist(self, playlist: str) -> None:
        if not self.tracks:
            raise MediaError("No demo tracks are available.")
        self.index = (self.index + 1) % len(self.tracks)
        self.position = 0.0
        self.updated = self.clock()
        self.state = "playing"

    async def show_playlist(self, playlist: str) -> None:
        pass
