"""Terminal fallback and read-only player diagnostics."""

import argparse
import asyncio
from contextlib import suppress
import select
import sys

from pydantic import ValidationError

from .controller import Conflict, Controller, Settings, State
from .media import MediaError, MockMediaBackend, SpotifyAppleScriptBackend
from .ownership import player_ownership

KEYS = {
    "p": "pause", "r": "resume", "b": "bingo", "n": "next",
    "v": "previous", "s": "restart", "q": "stop",
}


async def run(args: argparse.Namespace, config: Settings) -> int:
    media = MockMediaBackend() if args.mock else SpotifyAppleScriptBackend()
    if args.status:
        status = await media.get_status()
        print(f"Player state: {status.state}")
        if status.track:
            print(f"{status.track.title} — {status.track.artist}")
            print(f"Position: {status.position:.2f} / {status.track.duration:.2f} seconds")
        else:
            print("Open a playlist and select a song in Spotify.")
        return 0
    controller = Controller(media)
    with player_ownership(args.mock):
        timer = None
        try:
            await controller.command("start", config)
            timer = asyncio.create_task(controller.run())
            interactive = sys.stdin.isatty()
            if interactive:
                print("Enter a key and press Return. p pause · r resume · b bingo · n next · "
                      "v previous · s restart · q quit")
            previous = ""
            while True:
                status = controller.status()
                if status.state == State.ERROR:
                    raise MediaError(status.last_error or "Playback failed.")
                track = status.track
                line = (
                    f"#{status.song_number} {status.state.upper()} "
                    f"{max(status.playback_remaining, status.gap_remaining):4.0f}s  "
                    f"{track.title if track else ''} — {track.artist if track else ''}"
                )
                if line != previous:
                    print(f"\r\033[K{line}" if interactive else line,
                          end="" if interactive else "\n", flush=True)
                    previous = line
                if interactive and select.select([sys.stdin], [], [], 0)[0]:
                    line = sys.stdin.readline()
                    if not line:
                        return 0
                    key = line.strip().lower()
                    if not key:
                        await asyncio.sleep(0.2)
                        continue
                    if key in KEYS:
                        try:
                            await controller.command(KEYS[key])
                        except Conflict as exc:
                            print(f"\n{exc}")
                    if key == "q":
                        return 0
                if timer.done():
                    timer.result()
                await asyncio.sleep(0.2)
        finally:
            await controller.shutdown()
            if timer:
                timer.cancel()
                with suppress(asyncio.CancelledError):
                    await timer
            if sys.stdin.isatty():
                print()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", type=int, default=30, help="Seconds played per song (default: 30)")
    parser.add_argument("--gap", type=int, default=3, help="Seconds between songs (default: 3)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offset", type=int, help="Start each song at this many seconds from the beginning")
    mode.add_argument("--continue-current", action="store_true", help="Start the first song from its current position")
    parser.add_argument("--mock", action="store_true", help="Use simulated media playback")
    parser.add_argument("--status", action="store_true", help="Read player status and exit")
    args = parser.parse_args()
    try:
        config = Settings(
            duration=args.duration, gap=args.gap,
            start_mode="offset" if args.offset is not None else
            "continue" if args.continue_current else "beginning",
            offset=30 if args.offset is None else args.offset,
        )
        return asyncio.run(run(args, config))
    except KeyboardInterrupt:
        return 130
    except (MediaError, ValidationError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
