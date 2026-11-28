# Working in Timed Media Controller

- The asyncio controller owns timers, transitions, and in-memory history. Both the CLI and FastAPI call it. The browser polls status and sends actions. Keep timing out of the browser.
- Core ownership covers `controller.py`, `media.py`, `ownership.py`, and their tests. Web ownership covers `app.py`, `static/`, and the API tests. Agree on the API before parallel changes.
- Run `uv sync --locked` and `uv run --no-sync pytest -q`. Use `./start.sh --mock` for UI work. Tests use the mock backend and a controllable monotonic clock. Live tests that alter playback require authorization.
- Use typed models for API data, monotonic time for countdowns, and subprocess argument lists with bounded timeouts for media commands. Serialize transitions and retain a single process lock for real Spotify control.
- Always use `tell application id "com.spotify.client"`. Group reads. Position is in seconds and Spotify's duration response is in milliseconds. Spotify can start playback after a skip and report old state briefly after transport commands, so confirm state before continuing.
- A saved playlist cue requires a link copied from the first track in the intended playlist. Passing a playlist URI alone can resume its old position. Confirm the expected track before starting the clock. Keep the saved plan separate from in-memory round history.
- Bind loopback by default. LAN mode requires a per-run bearer token, explicit Host and Origin checks, and a custom control header for mutations. Keep credentials out of URLs and request logs. Never send executable paths or AppleScript from clients. Keep the frontend dependency-free and local.
