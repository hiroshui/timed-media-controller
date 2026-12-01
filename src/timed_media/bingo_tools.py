"""Optional card preparation and local guest calls, independent of the media backend."""

import csv
from dataclasses import dataclass
import io
import random
import re
import secrets
from typing import Literal
import unicodedata

from pydantic import BaseModel, Field

from .controller import Conflict, HistoryEntry, State, Status


Pattern = Literal["One line", "Two lines", "Three lines", "Four corners", "Full card"]


class CardRequest(BaseModel):
    songs: str = Field(min_length=1, max_length=40000)
    count: int = Field(ge=1, le=60, strict=True)
    size: Literal[3, 4, 5]


class Song(BaseModel):
    title: str
    artist: str

    def key(self) -> tuple[str, str]:
        def normalize(text: str) -> str:
            return " ".join(unicodedata.normalize("NFKC", text).casefold().split())
        return normalize(self.title), normalize(self.artist)


class CardCheck(BaseModel):
    number: int = Field(ge=1, le=60, strict=True)
    pattern: Pattern


class CardResult(BaseModel):
    won: bool
    marked: list[bool]
    ambiguous: list[Song]
    lines: int


class GuestCall(BaseModel):
    room: str = Field(pattern=r"^[A-Za-z0-9_-]{16}$")
    table: int = Field(ge=1, le=99, strict=True)


class CallSettings(BaseModel):
    enabled: bool


@dataclass
class Cards:
    size: int
    grids: list[list[Song]]
    history_start: int
    round_number: int | None = None


def parse_songs(text: str) -> list[Song]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    header = {field.strip().casefold(): field for field in (reader.fieldnames or [])}
    pairs = []
    if {"title", "artist"} <= header.keys():
        pairs = [(row.get(header["title"]), row.get(header["artist"])) for row in reader]
    else:
        for line in text.splitlines():
            if line.strip():
                parts = re.split(r"\s+[–—-]\s+", line.strip(), maxsplit=1)
                if len(parts) != 2:
                    raise Conflict("Enter one Title – Artist per line or CSV with title,artist columns.")
                pairs.append(tuple(parts))
    result = {}
    for title, artist in pairs:
        if not title or not artist or not title.strip() or not artist.strip() or max(len(title), len(artist)) > 240:
            raise Conflict("Each song needs a title and artist of up to 240 characters.")
        song = Song(title=title.strip(), artist=artist.strip())
        result[song.key()] = song
    return list(result.values())


def active_round(status: Status) -> bool:
    return status.state in {State.PLAYING, State.PAUSED, State.GAP, State.TRANSITIONING}


class BingoTools:
    def __init__(self):
        self.deck: Cards | None = None
        self.room: str | None = None
        self.room_round: int | None = None
        self.tables: dict[int, bool] = {}
        self.review_table: int | None = None

    def sync(self, status: Status) -> None:
        if (
            self.deck and self.deck.round_number is None and status.song_number
            and status.state in {State.PLAYING, State.PAUSED, State.GAP}
        ):
            self.deck.round_number = status.round_number
        if not active_round(status) or status.round_number != self.room_round:
            self.room = self.room_round = self.review_table = None
            self.tables.clear()
        elif self.review_table is not None and status.pause_reason != "bingo":
            self.tables.pop(self.review_table, None)
            self.review_table = None

    def generate(self, request: CardRequest, status: Status) -> Cards:
        if active_round(status) or status.state == State.ERROR and status.song_number:
            raise Conflict("Prepare the cards before starting the round.")
        songs = parse_songs(request.songs)
        cells = request.size ** 2
        if len(songs) < cells:
            raise Conflict(f"Enter at least {cells} distinct songs for this grid.")
        grids = []
        seen = set()
        while len(grids) < request.count:
            grid = random.sample(songs, cells)
            key = tuple(song.key() for song in grid)
            if key not in seen:
                seen.add(key)
                grids.append(grid)
        self.deck = Cards(request.size, grids, status.history_count)
        return self.deck

    def check(self, request: CardCheck, status: Status, history: list[HistoryEntry]) -> CardResult:
        self.sync(status)
        deck = self.deck
        if deck is None or deck.round_number != status.round_number or request.number > len(deck.grids):
            raise Conflict("This card is not assigned to the current round.")
        heard: dict[tuple[str, str], set[str]] = {}
        for entry in history[deck.history_start:]:
            if entry.round_number == status.round_number and entry.played_seconds > 0 and entry.outcome != "error":
                key = Song(title=entry.track.title, artist=entry.track.artist).key()
                heard.setdefault(key, set()).add(entry.track.id)
        grid = deck.grids[request.number - 1]
        marks = [len(heard.get(song.key(), ())) == 1 for song in grid]
        ambiguous = [song for song in grid if len(heard.get(song.key(), ())) > 1]
        size = deck.size
        lines = sum(all(marks[i * size + j] for j in range(size)) for i in range(size))
        lines += sum(all(marks[j * size + i] for j in range(size)) for i in range(size))
        lines += all(marks[i * (size + 1)] for i in range(size))
        lines += all(marks[(i + 1) * (size - 1)] for i in range(size))
        if request.pattern == "Four corners":
            won = all(marks[i] for i in (0, size - 1, size * (size - 1), size ** 2 - 1))
        elif request.pattern == "Full card":
            won = all(marks)
        else:
            won = lines >= {"One line": 1, "Two lines": 2, "Three lines": 3}[request.pattern]
        return CardResult(won=won, marked=marks, ambiguous=ambiguous, lines=lines)

    def enable_calls(self, enabled: bool, status: Status) -> None:
        self.sync(status)
        if enabled and not active_round(status):
            raise Conflict("Start the round before enabling guest calls.")
        if enabled and self.room is None:
            self.room = secrets.token_urlsafe(12)
            self.room_round = status.round_number
        elif not enabled:
            self.room = self.room_round = self.review_table = None
            self.tables.clear()

    def submit(self, call: GuestCall, status: Status) -> None:
        self.sync(status)
        if self.room != call.room:
            raise Conflict("Guest calls are closed for this round.")
        if call.table in self.tables:
            raise Conflict("This table has already called Bingo in this round.")
        self.tables[call.table] = False
