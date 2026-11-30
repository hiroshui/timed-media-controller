"""Saved Spotify playlist and cue links for the host's round plan."""

import json
import logging
from pathlib import Path
import re
import tempfile
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .controller import Conflict, Settings
from .media import MediaError

MAX_PLAYLISTS = 12
PlaylistSlot = Annotated[int, Field(ge=1, le=MAX_PLAYLISTS)]
logger = logging.getLogger(__name__)


def spotify_id(value: str, kind: str) -> str:
    item = "[A-Za-z0-9]{22}"
    pattern = (
        rf"(?:spotify:{kind}:|https://open\.spotify\.com/(?:intl-[a-z]{{2}}(?:-[a-z]{{2}})?/)?{kind}/)"
        rf"({item})(?:/?(?:\?[^\s#]*)?)?"
    )
    match = re.fullmatch(pattern, value.strip(), re.IGNORECASE | re.ASCII)
    if not match:
        raise ValueError(f"Paste a Spotify {kind} link from Share → Copy link.")
    return match[1]


class Playlist(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=80)
    playlist: str = Field(max_length=400)
    first_track: str = Field(default="", max_length=400)
    pattern: str = Field(default="One line", max_length=48)
    song_total: int | None = Field(default=None, ge=1, le=10000, strict=True)
    shuffle: bool = Field(default=True, strict=True)
    settings: Settings = Field(default_factory=Settings)

    @field_validator("shuffle")
    @classmethod
    def enable_legacy_shuffle(cls, value: bool) -> bool:
        # Older saves can contain false. Shuffle is now part of playback policy.
        return True

    @field_validator("name", "pattern")
    @classmethod
    def clean_text(cls, value: str) -> str:
        value = value.strip()
        if not value or not value.isprintable():
            raise ValueError("Enter a single line of text.")
        return value

    @field_validator("playlist", "first_track")
    @classmethod
    def clean_link(cls, value: str, info) -> str:
        if info.field_name == "first_track" and not value.strip():
            return ""
        kind = "playlist" if info.field_name == "playlist" else "track"
        return f"spotify:{kind}:{spotify_id(value, kind)}"


class PlaylistBackup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1, le=1, strict=True)
    playlists: dict[PlaylistSlot, Playlist] = Field(max_length=MAX_PLAYLISTS)


class PlaylistSeed(Playlist):
    slot: PlaylistSlot


class EventSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    guests: list[str] = Field(default_factory=list, max_length=80)
    credits_message: str = Field(default="Danke fürs Spielen!", min_length=1, max_length=140)

    @field_validator("guests")
    @classmethod
    def validate_guests(cls, guests: list[str]) -> list[str]:
        if any(not name or len(name) > 80 or not name.isprintable() for name in guests):
            raise ValueError("Enter one printable name per line, up to 80 characters.")
        return guests


class SessionEstimate(BaseModel):
    seconds: int
    song_count: int
    playlist_title: str

    @classmethod
    def for_playlist(cls, title: str | None, count: int | None, config: Settings) -> "SessionEstimate | None":
        if title is None or count is None:
            return None
        return cls(
            seconds=count * config.duration + (count - 1) * config.gap_seconds,
            song_count=count, playlist_title=title,
        )


class PlaylistStore:
    def __init__(self, path: Path | None = None):
        self.path = path
        self.entries: dict[int, Playlist] = {}
        self.seeded_files: set[str] = set()
        self.event = EventSettings()
        if path and path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if "version" in raw:
                    files = raw.pop("seeded_files", [])
                    self.event = EventSettings.model_validate(raw.pop("event", {}))
                    if not isinstance(files, list) or not all(isinstance(name, str) for name in files):
                        raise ValueError("Invalid playlist seed file record.")
                    self.seeded_files = set(files)
                    raw = PlaylistBackup.model_validate(raw).playlists
                self.entries = {
                    int(slot): Playlist.model_validate(entry)
                    for slot, entry in raw.items() if 1 <= int(slot) <= MAX_PLAYLISTS
                }
            except (OSError, ValueError, AttributeError, TypeError) as exc:
                raise MediaError(f"Could not read the saved playlist plan at {path}: {exc}") from exc

    def load_seeds(self, directory: Path) -> None:
        entries = self.entries.copy()
        loaded = self.seeded_files.copy()
        for file in sorted(directory.glob("*.json")):
            if file.name in loaded or not file.is_file():
                continue
            try:
                raw = json.loads(file.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict) and "slot" in raw:
                    seed = PlaylistSeed.model_validate(raw)
                    incoming = {seed.slot: Playlist.model_validate(seed.model_dump(exclude={"slot"}))}
                else:
                    incoming = PlaylistBackup.model_validate(raw).playlists
            except (OSError, ValueError) as exc:
                logger.warning("Could not load playlist seed %s: %s", file.name, exc)
                continue
            for slot, playlist in incoming.items():
                if slot in entries:
                    logger.info("Playlist seed %s skipped occupied slot %s", file.name, slot)
                else:
                    entries[slot] = playlist
            loaded.add(file.name)
        if loaded != self.seeded_files:
            self._save(entries, loaded, self.event)

    def get(self, slot: int) -> Playlist:
        try:
            return self.entries[slot]
        except KeyError as exc:
            raise Conflict("Save a playlist in this slot first.") from exc

    def update(self, slot: int, playlist: Playlist | None) -> None:
        next_entries = self.entries.copy()
        if playlist is None:
            next_entries.pop(slot, None)
        else:
            next_entries[slot] = playlist
        self.replace(next_entries)

    def replace(self, next_entries: dict[int, Playlist]) -> None:
        self._save(next_entries, self.seeded_files, self.event)

    def save_event(self, event: EventSettings) -> None:
        self._save(self.entries, self.seeded_files, event)

    def _save(self, next_entries: dict[int, Playlist], seeded_files: set[str], event: EventSettings) -> None:
        if self.path:
            pending = None
            try:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.path.parent, delete=False,
                ) as file:
                    pending = Path(file.name)
                    backup = PlaylistBackup(version=1, playlists=next_entries).model_dump()
                    json.dump({**backup, "seeded_files": sorted(seeded_files), "event": event.model_dump()}, file)
                pending.replace(self.path)
            except OSError as exc:
                raise MediaError(f"Could not save the playlist plan: {exc}") from exc
            finally:
                if pending:
                    pending.unlink(missing_ok=True)
        self.entries = next_entries
        self.seeded_files = seeded_files
        self.event = event
