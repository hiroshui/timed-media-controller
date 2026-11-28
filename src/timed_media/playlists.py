"""Saved Spotify playlist and cue links for the host's round plan."""

import json
from pathlib import Path
import re
import tempfile
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .controller import Conflict
from .media import MediaError

MAX_PLAYLISTS = 12
PlaylistSlot = Annotated[int, Field(ge=1, le=MAX_PLAYLISTS)]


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
    shuffle: bool = Field(default=False, strict=True)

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


class PlaylistStore:
    def __init__(self, path: Path | None = None):
        self.path = path
        self.entries: dict[int, Playlist] = {}
        if path and path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                self.entries = {
                    int(slot): Playlist.model_validate(entry)
                    for slot, entry in raw.items() if 1 <= int(slot) <= MAX_PLAYLISTS
                }
            except (OSError, ValueError, AttributeError, TypeError) as exc:
                raise MediaError(f"Could not read the saved playlist plan at {path}: {exc}") from exc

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
        if self.path:
            pending = None
            try:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.path.parent, delete=False,
                ) as file:
                    pending = Path(file.name)
                    json.dump({key: entry.model_dump() for key, entry in next_entries.items()}, file)
                pending.replace(self.path)
            except OSError as exc:
                raise MediaError(f"Could not save the playlist plan: {exc}") from exc
            finally:
                if pending:
                    pending.unlink(missing_ok=True)
        self.entries = next_entries
