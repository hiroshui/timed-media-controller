"""Local HTTP control and read-only status for the shared playback controller."""

import argparse
import asyncio
from collections import deque
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from ipaddress import ip_address, ip_network
import logging
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Path as RoutePath, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import qrcode
import uvicorn

from .audio import AudioOutputs, MacAudio, MockAudio
from .bingo_tools import BingoTools, CardCheck, CardRequest, CardResult, Cards, CallSettings, GuestCall
from .controller import Conflict, Controller, HistoryEntry, Round, Settings, State, Status, ViewerStatus
from .media import MediaError, MockMediaBackend, SpotifyAppleScriptBackend, Track
from .ownership import player_ownership
from .playlists import EventSettings, MAX_PLAYLISTS, Playlist, PlaylistBackup, PlaylistStore, SessionEstimate

STATIC = Path(__file__).with_name("static")
LAN_NETWORKS = tuple(ip_network(block) for block in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
))
LoginRole = Literal["host", "viewer"]
TV_PAIR_START = "/api/tv-pair/start"
TV_PAIR_CLAIM = "/api/tv-pair/claim"
TV_PAIR_APPROVE = "/api/tv-pair/approve"
PAIR_COOKIE = "timed-media-tv-approval"
GUEST_CALL = "/api/bingo-tools/guest"
LOGIN_PATHS = {"/api/auth/host", "/api/auth/viewer", TV_PAIR_START, TV_PAIR_CLAIM, GUEST_CALL}
PAIR_TTL = 120
MAX_TV_PAIRS = 32
PIN_ATTEMPTS = 5
PIN_WINDOW_SECONDS = 60
CLIENT_RECENT_SECONDS = 8


class PinLogin(BaseModel):
    pin: str = Field(pattern=r"^[0-9]{6}$", min_length=6, max_length=6, strict=True)


class LoginSession(BaseModel):
    token: str


class TVPairID(BaseModel):
    pair_id: str = Field(pattern=r"^[A-Za-z0-9_-]{22}$")


class TVPairClaim(TVPairID):
    claim: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class TVPairSetup(TVPairClaim):
    qr: list[list[bool]]
    expires_in: int


@dataclass
class PendingTVPair:
    claim: str
    expires: float
    approved: bool = False


class AudioSelection(BaseModel):
    device: int = Field(ge=1, le=2**32 - 1, strict=True)


class PlaylistConfirmation(BaseModel):
    confirm: str = Field(max_length=80)
    playlist: str = Field(max_length=400)


class PlaylistReset(PlaylistConfirmation):
    expected_round: int = Field(ge=1, strict=True)


class PlaylistSwitch(BaseModel):
    expected_round: int = Field(ge=1, strict=True)
    playlist: str = Field(max_length=400)
    config: Settings | None = None


class PlaylistTotal(BaseModel):
    song_total: int | None = Field(ge=1, le=10000, strict=True)


class PlaylistSettings(BaseModel):
    playlist: str = Field(max_length=400)
    settings: Settings


class RoundPosition(BaseModel):
    round_number: int = Field(ge=1, strict=True)
    song_number: int = Field(ge=1, strict=True)


class ViewerDisclosure(RoundPosition):
    reveal: bool = Field(strict=True)


class BingoResult(RoundPosition):
    winner: str = Field(default="", max_length=100)


class HostDashboard(Status):
    session_estimate: SessionEstimate | None
    event: EventSettings


class TVDashboard(ViewerStatus):
    session_estimate: SessionEstimate | None
    guest_qr: list[list[bool]] | None = None
    review_table: int | None = None


class BingoToolsStatus(BaseModel):
    deck: Cards | None
    lan_enabled: bool
    guest_enabled: bool
    pending_tables: list[int]
    round_pattern: str | None


class PairingAddress(BaseModel):
    base_url: str
    phone_qr: list[list[bool]]
    tv_qr: list[list[bool]]


class Preflight(BaseModel):
    player_available: bool
    player_state: str | None
    output: str | None
    output_error: str | None
    lan_enabled: bool
    phone_connected: bool
    tv_connected: bool
    pairing: list[PairingAddress]
    track_test_available: bool


def qr_matrix(url: str) -> list[list[bool]]:
    code = qrcode.QRCode()
    code.add_data(url)
    return code.get_matrix()


def lan_ip(value: str) -> bool:
    try:
        return any(ip_address(value) in network for network in LAN_NETWORKS)
    except ValueError:
        return False


def create_app(
    controller: Controller,
    hosts: set[str],
    token: str | None = None,
    mock: bool = False,
    playlists: PlaylistStore | None = None,
    seed_dir: Path | None = None,
    viewer_token: str | None = None,
    pins: dict[LoginRole, str] | None = None,
) -> FastAPI:
    store = playlists if playlists is not None else PlaylistStore()
    audio_lock = asyncio.Lock()
    audio: MacAudio | MockAudio | None = MockAudio() if mock else None
    failed_attempts: dict[LoginRole, deque[float]] = {"host": deque(), "viewer": deque()}
    pending_tv_pairs: dict[str, PendingTVPair] = {}
    bingo_tools = BingoTools()
    guest_review_lock = asyncio.Lock()
    approval_cookie = secrets.token_urlsafe(32)
    phone_seen = tv_seen = float("-inf")
    pairing = []
    if token is not None:
        for authority in sorted(hosts):
            if lan_ip(authority.split(":", 1)[0]):
                url = f"http://{authority}"
                pairing.append(PairingAddress(base_url=url, phone_qr=qr_matrix(url), tv_qr=qr_matrix(url + "/viewer")))

    def audio_backend() -> MacAudio | MockAudio:
        nonlocal audio
        if audio is None:
            audio = MacAudio()
        return audio
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with player_ownership(mock):
            controller.load_checkpoint()
            if seed_dir is not None:
                store.load_seeds(seed_dir)
            worker = asyncio.create_task(controller.run())
            try:
                yield
            finally:
                await controller.shutdown()
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        nonlocal phone_seen, tv_seen
        authorities = request.headers.getlist("host")
        host = authorities[0].lower() if len(authorities) == 1 else ""
        origins = request.headers.getlist("origin")
        peer = request.client.host if request.client else ""
        if host not in hosts or (origins and origins != [f"http://{host}"]):
            return JSONResponse({"detail": "Invalid Host or Origin."}, 403)
        if peer != "127.0.0.1" and (token is None or not lan_ip(peer)):
            return JSONResponse({"detail": "This address cannot access the controller."}, 403)
        if request.url.path.startswith("/api/"):
            authorization = request.headers.getlist("authorization")
            is_login = request.method == "POST" and request.url.path in LOGIN_PATHS
            required = None if is_login else (
                (viewer_token or token) if request.url.path == "/api/viewer" else token
            )
            can_approve = request.method in {"GET", "POST"} and request.url.path == TV_PAIR_APPROVE and secrets.compare_digest(
                request.cookies.get(PAIR_COOKIE, "").encode("utf-8"), approval_cookie.encode("ascii"),
            )
            if required is not None and not can_approve and (
                len(authorization) != 1 or not secrets.compare_digest(
                    authorization[0].encode("utf-8"), f"Bearer {required}".encode("ascii")
                )
            ):
                return JSONResponse({"detail": "Enter the six-digit PIN shown on the Mac."}, 401)
            if request.method not in {"GET", "HEAD"} and request.headers.getlist(
                "x-timed-media-control"
            ) != ["1"]:
                return JSONResponse({"detail": "Missing control request header."}, 403)
        response = await call_next(request)
        if response.status_code == 200 and request.method == "GET":
            if request.url.path == "/api/status" and peer != "127.0.0.1":
                phone_seen = time.monotonic()
            elif request.url.path == "/api/viewer":
                tv_seen = time.monotonic()
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
        )
        return response

    @app.exception_handler(Conflict)
    async def conflict(request: Request, exc: Conflict):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(MediaError)
    async def unavailable(request: Request, exc: MediaError):
        return JSONResponse({"detail": str(exc)}, 503)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/preflight")
    async def preflight() -> Preflight:
        output = output_error = None
        try:
            async with audio_lock:
                devices = await asyncio.to_thread(lambda: audio_backend().outputs())
            output = next((device.name for device in devices.devices if device.id == devices.selected), None)
        except MediaError as exc:
            output_error = str(exc)
        current = controller.status()
        now = time.monotonic()
        return Preflight(
            player_available=current.player_available, player_state=current.player_state, output=output,
            output_error=output_error, lan_enabled=token is not None,
            phone_connected=now - phone_seen < CLIENT_RECENT_SECONDS, tv_connected=now - tv_seen < CLIENT_RECENT_SECONDS,
            pairing=pairing, track_test_available=controller.can_test_track_change(),
        )

    @app.post("/api/preflight/next")
    async def preflight_next() -> Track:
        return await controller.test_track_change()

    @app.get("/api/preflight/tv-pin")
    async def preflight_tv_pin() -> PinLogin:
        if token is None or pins is None:
            raise HTTPException(404, "The TV PIN is only available in LAN mode.")
        return PinLogin(pin=pins["viewer"])

    @app.post("/api/auth/{role}")
    async def login(role: LoginRole, credentials: PinLogin, response: Response) -> LoginSession:
        role_token = token if role == "host" else viewer_token
        if pins is None or role not in pins or role_token is None:
            raise HTTPException(404, "PIN sign-in is unavailable.")

        attempts = failed_attempts[role]
        now = time.monotonic()
        while attempts and now - attempts[0] >= PIN_WINDOW_SECONDS:
            attempts.popleft()
        if len(attempts) >= PIN_ATTEMPTS:
            retry_after = max(1, int(attempts[0] + PIN_WINDOW_SECONDS - now + 0.999))
            raise HTTPException(
                429, f"Too many incorrect PIN attempts. Try again in {retry_after} seconds.",
                headers={"Retry-After": str(retry_after)},
            )
        if not secrets.compare_digest(credentials.pin, pins[role]):
            attempts.append(now)
            raise HTTPException(401, "Incorrect PIN. Check the six digits shown on the Mac.")
        if role == "host":
            response.set_cookie(PAIR_COOKIE, approval_cookie, path=TV_PAIR_APPROVE, httponly=True, samesite="strict")
        return LoginSession(token=role_token)

    def find_tv_pair(pair_id: str) -> PendingTVPair:
        pair = pending_tv_pairs.get(pair_id)
        if pair is None or pair.expires <= time.monotonic():
            pending_tv_pairs.pop(pair_id, None)
            raise HTTPException(404, "This TV pairing code has expired. Generate a new one on the TV.")
        return pair

    @app.post(TV_PAIR_START)
    async def start_tv_pair(request: Request) -> TVPairSetup:
        if token is None or viewer_token is None:
            raise HTTPException(404, "TV pairing is only available in LAN mode.")
        authority = request.headers["host"].lower()
        if not lan_ip(authority.split(":", 1)[0]):
            raise HTTPException(409, "Open the TV viewer using the Wi-Fi address shown on the Mac.")
        now = time.monotonic()
        for key in [key for key, pair in pending_tv_pairs.items() if pair.expires <= now]:
            del pending_tv_pairs[key]
        if len(pending_tv_pairs) >= MAX_TV_PAIRS:
            raise HTTPException(429, "Too many pending TV codes. Wait for them to expire and try again.")
        pair_id, claim = secrets.token_urlsafe(16), secrets.token_urlsafe(32)
        pending_tv_pairs[pair_id] = PendingTVPair(claim, now + PAIR_TTL)
        return TVPairSetup(
            pair_id=pair_id, claim=claim, qr=qr_matrix(f"http://{authority}/#pair-tv={pair_id}"), expires_in=PAIR_TTL,
        )

    @app.post(TV_PAIR_APPROVE, status_code=204)
    async def approve_tv_pair(body: TVPairID) -> Response:
        find_tv_pair(body.pair_id).approved = True
        return Response(status_code=204)

    @app.get(TV_PAIR_APPROVE, status_code=204)
    async def check_tv_pair_approval() -> Response:
        if token is None or viewer_token is None:
            raise HTTPException(404, "TV pairing is only available in LAN mode.")
        return Response(status_code=204)

    @app.post(TV_PAIR_CLAIM, response_model=LoginSession | None)
    async def claim_tv_pair(body: TVPairClaim) -> LoginSession | None:
        pair = find_tv_pair(body.pair_id)
        if not secrets.compare_digest(pair.claim, body.claim):
            raise HTTPException(404, "This TV pairing code is invalid.")
        if not pair.approved:
            return None
        del pending_tv_pairs[body.pair_id]
        assert viewer_token is not None
        return LoginSession(token=viewer_token)

    @app.get("/api/status")
    async def status(preview_slot: Annotated[int | None, Query(ge=1, le=MAX_PLAYLISTS)] = None) -> HostDashboard:
        current = controller.status()
        estimate = SessionEstimate.for_playlist(current.round_name, current.song_total, current.config)
        if current.state in {State.IDLE, State.STOPPED, State.ERROR} and preview_slot is not None:
            plan = store.entries.get(preview_slot)
            if plan:
                estimate = SessionEstimate.for_playlist(plan.name, plan.song_total, plan.settings)
        return HostDashboard(**current.model_dump(), session_estimate=estimate, event=store.event)

    @app.get("/api/viewer")
    async def viewer_status() -> TVDashboard:
        view = controller.viewer_status()
        estimate = SessionEstimate.for_playlist(view.playlist_title, view.song_total, controller.config)
        current = controller.status()
        bingo_tools.sync(current)
        review = bingo_tools.review_table if current.pause_reason == "bingo" else None
        return TVDashboard(
            **view.model_dump(), session_estimate=estimate, review_table=review,
            guest_qr=guest_qr() if review is None else None,
        )

    def guest_qr() -> list[list[bool]] | None:
        return guest_code if bingo_tools.room == guest_code_room else None

    guest_code: list[list[bool]] | None = None
    guest_code_room: str | None = None

    @app.get("/api/bingo-tools")
    async def bingo_tools_status() -> BingoToolsStatus:
        current = controller.status()
        bingo_tools.sync(current)
        return BingoToolsStatus(
            deck=bingo_tools.deck, lan_enabled=token is not None, guest_enabled=bingo_tools.room is not None,
            pending_tables=[table for table, handled in bingo_tools.tables.items() if not handled],
            round_pattern=current.winning_pattern,
        )

    @app.post("/api/bingo-tools/cards")
    async def generate_bingo_cards(body: CardRequest) -> Cards:
        return bingo_tools.generate(body, controller.status())

    @app.post("/api/bingo-tools/check")
    async def check_bingo_card(body: CardCheck) -> CardResult:
        return bingo_tools.check(body, controller.status(), controller.history)

    @app.put("/api/bingo-tools/guest")
    async def enable_bingo_calls(body: CallSettings, request: Request) -> BingoToolsStatus:
        nonlocal guest_code, guest_code_room
        address = request.headers["host"].lower()
        if not lan_ip(address.split(":", 1)[0]) and pairing:
            address = pairing[0].base_url.removeprefix("http://")
        if body.enabled and (token is None or not lan_ip(address.split(":", 1)[0])):
            raise Conflict("Start in LAN mode to enable guest calls.")
        bingo_tools.enable_calls(body.enabled, controller.status())
        guest_code_room = bingo_tools.room
        guest_code = qr_matrix(f"http://{address}/guest#room={guest_code_room}") if guest_code_room else None
        return await bingo_tools_status()

    @app.post(GUEST_CALL, status_code=204)
    async def submit_bingo_call(body: GuestCall) -> Response:
        bingo_tools.submit(body, controller.status())
        return Response(status_code=204)

    @app.post("/api/bingo-tools/calls/{table}/review")
    async def review_bingo_call(table: int) -> Status:
        async with guest_review_lock:
            bingo_tools.sync(controller.status())
            if bingo_tools.review_table is not None:
                raise Conflict("Finish the current Bingo review before opening another.")
            if bingo_tools.tables.get(table) is not False or bingo_tools.room_round is None:
                raise Conflict("This call is no longer waiting.")
            room = bingo_tools.room
            result = await controller.command("bingo", expected_round=bingo_tools.room_round)
            if bingo_tools.room == room:
                bingo_tools.tables[table] = True
                bingo_tools.review_table = table
            return result

    @app.post("/api/viewer/reveal")
    async def viewer_reveal(disclosure: ViewerDisclosure) -> Status:
        return await controller.reveal_to_viewers(
            disclosure.reveal, disclosure.round_number, disclosure.song_number,
        )

    @app.get("/api/config")
    async def get_config() -> Settings:
        return controller.config

    @app.put("/api/config")
    async def put_config(config: Settings) -> Status:
        return await controller.settings(config)

    @app.post("/api/session/start")
    async def start(config: Settings | None = None) -> Status:
        result = await controller.command("start", config)
        bingo_tools.sync(result)
        return result

    @app.post("/api/session/{action}")
    async def session(action: Literal["pause", "resume", "restore", "stop"]) -> Status:
        result = await controller.command(action)
        bingo_tools.sync(result)
        return result

    @app.post("/api/playback/{action}")
    async def playback(action: Literal["next", "previous", "restart", "full-song"]) -> Status:
        return await controller.command(action)

    @app.post("/api/bingo")
    async def bingo() -> Status:
        return await controller.command("bingo")

    @app.post("/api/bingo/confirm")
    async def confirm_bingo(result: BingoResult) -> Status:
        return await controller.confirm_bingo(
            result.round_number, result.song_number, store.event.credits_message, result.winner,
        )

    @app.post("/api/bingo/credits/{display}")
    async def show_credits(display: Literal["list", "hidden"], position: RoundPosition) -> Status:
        return await controller.show_credits(display, position.round_number, position.song_number)

    @app.put("/api/event")
    async def save_event(event: EventSettings) -> EventSettings:
        store.save_event(event)
        return store.event

    @app.post("/api/viewer/welcome")
    async def welcome_guests() -> Status:
        return await controller.start_welcome(store.event.guests)

    @app.get("/api/history")
    async def history() -> list[HistoryEntry]:
        return controller.history

    @app.post("/api/history/clear", status_code=204)
    async def clear() -> Response:
        await controller.clear()
        bingo_tools.deck = None
        bingo_tools.sync(controller.status())
        return Response(status_code=204)

    Slot = Annotated[int, RoutePath(ge=1, le=MAX_PLAYLISTS)]

    @app.get("/api/playlists")
    async def list_playlists() -> dict[int, Playlist]:
        return store.entries

    @app.get("/api/playlists/export")
    async def export_playlists() -> PlaylistBackup:
        return PlaylistBackup(version=1, playlists=store.entries)

    @app.put("/api/playlists")
    async def import_playlists(backup: PlaylistBackup) -> dict[int, Playlist]:
        store.replace(backup.playlists)
        return store.entries

    @app.put("/api/playlists/{slot}")
    async def save_playlist(slot: Slot, playlist: Playlist) -> Playlist:
        existing = store.entries.get(slot)
        if existing and existing.playlist == playlist.playlist and "settings" not in playlist.model_fields_set:
            playlist = playlist.model_copy(update={"settings": existing.settings})
        store.update(slot, playlist)
        await controller.update_song_total(slot, playlist.playlist, playlist.song_total)
        return playlist

    @app.patch("/api/playlists/{slot}/settings")
    async def save_playlist_settings(slot: Slot, config: PlaylistSettings) -> Playlist:
        existing = store.get(slot)
        if config.playlist != existing.playlist:
            raise Conflict("The playlist changed. Review the selected slot and try again.")
        playlist = existing.model_copy(update={"settings": config.settings})
        store.update(slot, playlist)
        await controller.settings(config.settings, playlist_scope=(slot, playlist.playlist))
        return playlist

    @app.patch("/api/playlists/{slot}/total")
    async def save_song_total(slot: Slot, total: PlaylistTotal) -> Playlist:
        existing = store.get(slot)
        playlist = existing.model_copy(update={"song_total": total.song_total})
        store.update(slot, playlist)
        await controller.update_song_total(slot, playlist.playlist, playlist.song_total)
        return playlist

    @app.delete("/api/playlists/{slot}", status_code=204)
    async def remove_playlist(slot: Slot, confirmation: PlaylistConfirmation) -> Response:
        plan = store.get(slot)
        if (plan.name, plan.playlist) != (confirmation.confirm, confirmation.playlist):
            raise Conflict("The playlist changed or its name does not match. Review the slot and try again.")
        store.update(slot, None)
        return Response(status_code=204)

    @app.post("/api/playlists/{slot}/open", status_code=204)
    async def open_playlist(slot: Slot) -> Response:
        await controller.show_playlist(store.get(slot).playlist)
        return Response(status_code=204)

    @app.post("/api/playlists/{slot}/reset")
    async def reset_playlist(slot: Slot, reset: PlaylistReset) -> Status:
        plan = store.get(slot)
        if (plan.name, plan.playlist) != (reset.confirm, reset.playlist):
            raise Conflict("The playlist changed or its name does not match. Review the slot and try again.")
        return await controller.reset_playlist(
            Round(slot, plan.playlist, plan.name, plan.pattern, plan.song_total),
            reset.expected_round, plan.settings,
        )

    @app.post("/api/playlists/{slot}/switch")
    async def switch_playlist(slot: Slot, switch: PlaylistSwitch) -> Status:
        plan = store.get(slot)
        if plan.playlist != switch.playlist:
            raise Conflict("The playlist changed. Review the slot and try again.")
        result = await controller.start_playlist(
            Round(slot, plan.playlist, plan.name, plan.pattern, plan.song_total),
            switch.config or plan.settings, expected_round=switch.expected_round,
        )
        bingo_tools.sync(result)
        return result

    @app.post("/api/playlists/{slot}/{action}")
    async def start_playlist(
        slot: Slot, action: Literal["start", "use-current"], config: Settings | None = None,
    ) -> Status:
        plan = store.get(slot)
        result = await controller.start_playlist(
            Round(slot, plan.playlist, plan.name, plan.pattern, plan.song_total),
            config or plan.settings,
            use_current=(action == "use-current"),
        )
        bingo_tools.sync(result)
        return result

    @app.get("/api/audio")
    async def audio_status() -> AudioOutputs:
        async with audio_lock:
            return await asyncio.to_thread(audio_backend().outputs)

    @app.put("/api/audio")
    async def audio_select(selection: AudioSelection) -> AudioOutputs:
        async with audio_lock:
            return await asyncio.to_thread(audio_backend().select, selection.device)

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/viewer")
    async def viewer() -> FileResponse:
        return FileResponse(STATIC / "viewer.html")

    @app.get("/guest")
    async def guest() -> FileResponse:
        return FileResponse(STATIC / "guest.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mock", action="store_true", help="Use demo tracks")
    parser.add_argument("--lan", action="store_true", help="Enable PIN-protected access on trusted Wi-Fi")
    parser.add_argument("--port", type=int, choices=range(1, 65536), metavar="PORT", default=8765)
    parser.add_argument(
        "--log-level", choices=("debug", "info", "warning", "error", "critical"), default="info",
        help="Set the terminal log level (default: info)",
    )
    args = parser.parse_args()
    if not args.mock and sys.platform != "darwin":
        parser.error("Spotify control requires macOS. Use --mock for a demo.")
    logging.basicConfig(
        level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S",
    )
    addresses = set()
    if args.lan:
        try:
            output = subprocess.check_output(["/sbin/ifconfig", "-a"], text=True, timeout=3)
            addresses = {
                address for address in re.findall(r"^\s+inet ([\d.]+) ", output, re.MULTILINE)
                if lan_ip(address)
            }
        except (OSError, subprocess.SubprocessError) as exc:
            parser.error(f"Could not detect LAN addresses: {exc}")
        if not addresses:
            parser.error("Connect the Mac to a local network before using --lan.")
    hosts = {f"{address}:{args.port}" for address in addresses | {"127.0.0.1", "localhost"}}
    if args.port == 80:
        hosts.update(addresses | {"127.0.0.1", "localhost"})
    token = secrets.token_urlsafe(32) if args.lan else None
    viewer_token = secrets.token_urlsafe(32) if args.lan else None
    pins: dict[LoginRole, str] | None = None
    print(f"Open http://127.0.0.1:{args.port}", flush=True)
    if args.lan:
        host_pin = secrets.randbelow(1_000_000)
        viewer_pin = (host_pin + 1 + secrets.randbelow(999_999)) % 1_000_000
        pins = {"host": f"{host_pin:06d}", "viewer": f"{viewer_pin:06d}"}
        print("Trusted local network only. Open one of these URLs on the phone:", flush=True)
        for address in sorted(addresses):
            print(f"  http://{address}:{args.port}", flush=True)
            print(f"  TV: http://{address}:{args.port}/viewer", flush=True)
        print(f"Host PIN (Mac and phone): {pins['host']}", flush=True)
        print(f"TV viewer PIN (read-only): {pins['viewer']}", flush=True)
    media = MockMediaBackend() if args.mock else SpotifyAppleScriptBackend()
    data = Path.home() / "Library" / "Application Support" / "Timed Media Controller"
    try:
        playlists = PlaylistStore(None if args.mock else data / "playlists.json")
    except MediaError as exc:
        print(exc, file=sys.stderr)
        return 1
    uvicorn.run(
        create_app(
            Controller(media, checkpoint_path=None if args.mock else data / "round-state.json"),
            hosts, token, args.mock, playlists,
            Path.cwd() / "playlists", viewer_token=viewer_token, pins=pins,
        ),
        host="0.0.0.0" if args.lan else "127.0.0.1",
        port=args.port, log_level=args.log_level, access_log=False, proxy_headers=False, workers=1,
        timeout_graceful_shutdown=8,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
