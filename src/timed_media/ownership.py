"""Share a single Spotify controller lock across checkouts and entry points."""

from contextlib import contextmanager, nullcontext
from pathlib import Path
import os

from .media import MediaError


@contextmanager
def _spotify_lock():
    import fcntl

    root = Path.home() / "Library" / "Caches" / "timed-media-controller"
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(root / "spotify.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise MediaError(f"Could not open the Spotify controller lock: {exc}") from exc
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise MediaError("Another Timed Media Controller owns Spotify. Stop it first.") from exc
        yield
    finally:
        os.close(fd)


def player_ownership(mock: bool):
    return nullcontext() if mock else _spotify_lock()
