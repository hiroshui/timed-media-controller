# Timed Media Controller

A local macOS controller for timed song excerpts and host-led listening sessions. Pick a playlist in the desktop player, choose how long to play each song, then control the session from your browser or terminal. Audio stays in the player. The browser can close or refresh while the Python process continues the session.

## Quick start

Requires macOS, the Spotify desktop app, and [uv](https://docs.astral.sh/uv/). Homebrew users can install uv with `brew install uv`. The checkout defaults to Python 3.13 through uv and supports Python 3.11 or newer. The first start may need internet to fetch Python and dependencies. Once installed, the controller can run offline subject to the media player's own connectivity.

1. Open Spotify and select the Mac as the audio output. Start your playlist, choose shuffle in Spotify if desired, then pause. Disable repeat and autoplay beyond the playlist if you want it to end with the last song.
2. Run `./start.sh` in the repository and open **http://127.0.0.1:8765**. If macOS asks for permission, allow the launching terminal to automate Spotify under **System Settings → Privacy & Security → Automation**.
3. Pick song duration and gap, then select **Start session**. The default is 30 seconds per song and a 3-second gap. **Continue first song** uses the current position once, then subsequent songs begin at zero. A fixed offset is clamped to leave up to one second of the track available.
4. Use **BINGO** to pause while checking a card. **Resume** continues the remaining song or gap. **Previous**, **Next**, and **Restart song** start playback with a fresh countdown. **Stop** cancels the running session and pauses the player. Stop the server with Ctrl+C when finished.

**Audience mode** conceals the song and history on that browser tab. **Reveal song** toggles the current song's visibility. Use **Full history** for timestamps, approximate seconds played, and outcomes. History retains entries across Stop and Start in the same process. Stop, then use **Clear history** and confirm to reset it. Quitting the server clears all settings and history.

Run `./start.sh --mock` to try the interface with demo tracks and no Spotify controls. Bingo-card creation is handled externally.

## Phone remote

Run `./start.sh --lan` on the Mac and keep that terminal open. Join the same Wi-Fi from Safari or Chrome, open the private IPv4 URL printed by the app, and enter the access token printed separately underneath. In LAN mode the Mac browser also asks for the token. Tokens expire when the server restarts. If the Mac switches networks, restart the server to pick up the current addresses.

Use LAN mode only on a trusted local network. It uses plain HTTP, so people who can observe that network can read the token and session data. Keep the token private and use loopback mode for public or guest Wi-Fi. Keep the server off the public internet, including router port forwarding, tunnels, and public proxies. Audience mode is a visual setting. Anyone with the LAN token can see the track and control the session.

## Emergency terminal controls

Stop the web process first to release the Spotify lock.

```sh
uv run python -m timed_media.cli --duration 30 --gap 3
uv run python -m timed_media.cli --duration 45 --gap 5 --offset 30
```

Type a key followed by Return. **p** pauses, **r** resumes, **b** pauses for bingo, **n** advances, **v** goes back, **s** restarts, and **q** quits. Ctrl+C also pauses playback and exits. Use `--continue-current` to play the first song from its current position.

## Troubleshooting and limits

- Run `./scripts/diagnose-macos.sh` to read Spotify's status, selected track, and timing. Leave Spotify open and select a playable track. If Automation permission is denied, check the terminal's entry in System Settings.
- An ambiguous track change or failed seek stops the schedule. Check the player and select a track before starting again. Adjacent duplicate tracks are kept when Spotify's position reset makes the transition detectable. Spotify provides a track identifier, and consecutive identical entries at nearly the same position can be indistinguishable. Spotify also provides no reliable playlist-exhaustion signal through this integration.
- Spotify may start audio when advancing or after a natural track end. The controller requests a pause and waits for the state to settle before seeking and playing the next excerpt. A brief lead-in is possible. The elapsed duration is approximate and depends on Spotify and AppleScript response time.
- Keep the Mac awake and Spotify running during the event. The Mac's audio output is the baseline setup. Spotify Connect and Sonos timing and seeking are unverified.
- When a media command fails, the controller tries to pause and displays the error. If the app or player becomes unreachable or is force-killed, check the Spotify controls directly.
- Only one controller process can own Spotify for the logged-in user. The browser and CLI share that process lock. Multiple browsers connected to one web server see the same session.

## Local HTTP API

The UI reads `GET /api/status` for the session state, player status, track, position, both countdowns, song number, configuration, and errors. `GET /api/history` returns all played entries in order. `GET /health` checks the HTTP process, and `GET /api/config` returns the current settings.

Send `X-Timed-Media-Control: 1` with mutations and add `Authorization: Bearer <token>` to all API requests in LAN mode. Set defaults with `PUT /api/config` or pass the same JSON to `POST /api/session/start` to apply settings and start atomically. Accepted fields are `duration` (1–3600 seconds), `gap` (0–300 seconds), `start_mode` (`beginning`, `continue`, or `offset`), and `offset` (0–86400 seconds).

Other POST actions are `/api/session/{pause,resume,stop}`, `/api/playback/{next,previous,restart}`, `/api/bingo`, and `/api/history/clear`. Conflicting actions return HTTP 409, validation errors return 422, and media errors return 503.

## Media terms and license

This independent MIT-licensed project controls an open desktop player through macOS Automation. It handles playback commands and metadata locally. It does not capture or distribute audio, use Spotify credentials, or call the Spotify Web API.

Spotify's service terms limit use to personal, non-commercial use, and Spotify's Developer Policy restricts games using the Spotify Platform. Check the terms applicable to your use, particularly for music games, public playback, and distribution of a Spotify integration. Desktop automation alone does not establish permission. The backend contract can also support other players or lawfully obtained local audio in a future implementation. [Spotify terms for Germany](https://www.spotify.com/de/legal/end-user-agreement/), [Spotify Developer Policy](https://developer.spotify.com/policy)

[MIT license](LICENSE)
