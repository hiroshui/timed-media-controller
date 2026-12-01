# Timed Media Controller

A local macOS controller for timed song excerpts and host-led listening sessions. Pick a playlist in the desktop player, choose how long to play each song, then control the session from your browser or terminal. Audio stays in the player. The browser can close or refresh while the Python process continues the session.

## Screenshots

The host dashboard shows the playback timer, round progress, and playlist settings. These screenshots use the built-in demo tracks.

![Host dashboard during a music bingo round, showing playback controls and playlist settings](docs/screenshots/host-dashboard.png)

| Phone remote during a bingo pause | Read-only TV view during playback |
| --- | --- |
| <img src="docs/screenshots/mobile-bingo-pause.png" width="250" alt="Phone remote with the frozen countdown and buttons to resume the song or confirm bingo"> | <img src="docs/screenshots/tv-viewer.png" width="570" alt="TV view with the playlist name, winning pattern, and countdown while the song title is hidden"> |

## Quick start

Requires macOS, the Spotify desktop app, and [uv](https://docs.astral.sh/uv/). Homebrew users can install uv with `brew install uv`. The checkout defaults to Python 3.13 through uv and supports Python 3.11 or newer. The first start may need internet to fetch Python and dependencies. Once installed, the controller can run offline subject to the media player's own connectivity.

1. Open Spotify and select the Mac as the audio output. Start your playlist, then pause. Timed Media Controller enables shuffle when it starts a round or advances a song. Disable repeat and autoplay beyond the playlist if you want it to end with the last song.
2. Run `./start.sh` in the repository and open **http://127.0.0.1:8765**. If macOS asks for permission, allow the launching terminal to automate Spotify under **System Settings → Privacy & Security → Automation**.
3. Pick song duration and gap, then select **Start session**. The default is 30 seconds per song and a 3-second gap. **Continue first song** uses the current position once, then subsequent songs begin at zero. A fixed offset is clamped to leave up to one second of the track available.
4. Use **BINGO** to pause while checking a card. **Resume song** continues at the saved Spotify position with the remaining excerpt time. **Resume gap** continues a paused gap. **Restart song** plays the same title from zero with a fresh countdown and keeps its song number. **Previous** and **Next** move the song number back and forward when Spotify confirms the change. Confirm **Stop** to end the running session and pause the player. Stop the server with Ctrl+C when finished.

For phone or TV access, start with `./start.sh --lan`. The launch terminal shows the Wi-Fi address and both PINs. The default local-only launch is for the Mac browser and uses no PIN. See [Phone remote](#phone-remote).

Select a saved playlist to edit its song length, gap, and start position. **Apply settings** saves those values to that slot and applies them live when it is the active round. A duration change counts seconds already played in the current song. A gap change counts seconds already waited in the current gap. A paused session stays paused. Start-position changes take effect on the next song.

Under **Between songs**, choose **Fade out and in** to replace the configured gap with a Spotify volume fade during automatic transitions. The fade uses up to two seconds at each end, within the usual excerpt length. Songs play in sequence, and Spotify still needs time to switch tracks. Pause, Stop, and turning off the mode restore the saved Spotify volume. Use the Mac as the audio output for this mode. Volume control over Spotify Connect is unverified.

**Start selected playlist** starts the saved playlist shuffled, with its timing. For a session previously started from the current Spotify context without a saved slot, **Apply to current playback** uses the displayed timings in that session.

**Play full song** disables the excerpt cut for the current title. Spotify continues from the current position until the song ends. The normal gap and excerpt duration apply again on the next title.

**Estimated playlist** appears under the countdown in the dashboard and TV viewer when the current round has a song total. It uses the current playlist's song count, excerpt duration, and gaps between songs. The dashboard can preview the selected playlist while playback is stopped. Extra pauses and full-song overrides add time beyond the estimate.

**Audience mode** conceals the song and history on that browser tab. **Reveal song** toggles the current song's visibility. Use **Full history** for timestamps, approximate seconds played, and outcomes across all rounds. Stop, then use **Clear history** and confirm to erase it.

The web server saves the round and its history locally in `~/Library/Application Support/Timed Media Controller/round-state.json`. While playback is active it records progress about every two seconds and saves immediately after host actions. After an interruption or restart, select **Restore saved round**. Spotify must have the saved track selected. The round opens paused and waiting for **Resume**, which checks the track again. Explicitly stopping ends recovery for that round and keeps its history. Demo mode keeps history in memory.

Run `./start.sh --mock` to try the interface with demo tracks and no Spotify controls. Use `./start.sh --mock --lan --port 18765` to rehearse phone and TV pairing on a trusted network while the main app stays on its usual port. Existing paper cards work with the standard host workflow.

### Standalone macOS executable

Run `./scripts/build-macos.sh` on a build Mac with uv. On Apple Silicon it produces `dist/timed-media-controller-arm64`. Copy the executable to the target Mac and launch it from a terminal with `./timed-media-controller-arm64` or `./timed-media-controller-arm64 --lan --log-level info`. The executable bundles Python, dependencies, and the web UI. The target Mac still needs Spotify and macOS Automation permission. The build targets the build Mac's architecture and is for local testing. Public distribution would require a separate signing and notarization workflow.

## Plan, reset, or switch playlists

1. Under **Playlist rounds**, pick an empty slot and open **Edit selected playlist**. Enter the round's name, paste the playlist's **Share → Copy link** URL, and choose the winning pattern.
2. Under the playlist selector, enter **Total songs** and choose **Save total** to show `Song 3 of 25`. This also updates a round already using that slot. AppleScript supplies the current track only, so this total does not determine when playback ends.
3. Pick the slot and choose **Start selected playlist**. Spotify picks a song with shuffle enabled. During a running or paused round, choose another saved slot, choose **Switch and start**, and confirm. If Spotify keeps reporting the previous song, the app retries and pauses if it still cannot confirm the switch.
4. To reset an existing round, choose **Reset playlist**, confirm the prompt, then type the exact saved playlist name. The round is ready for a new shuffled start. Previous rounds stay in **Full history**.

There are 12 slots, shared by the Mac and connected phones. The plan is stored locally at `~/Library/Application Support/Timed Media Controller/playlists.json`. Each slot keeps its own timing, and the controller loads it when starting or switching playlists. A shuffled song starts at position zero unless **Fixed offset** is selected.

Use **Export JSON** in **Playlist rounds** to download all saved slots, including their playlist links, winning patterns, optional song totals, and timing. **Import JSON** loads a backup from the Mac or phone. Check the playlist count before confirming the replacement of all saved slots. Playback and round history continue when slots are replaced.

To remove a slot, open **Edit selected playlist → Delete playlist**, confirm the prompt, then type the exact playlist name. The current playback and earlier history remain available.

### Local starter playlists

Create a `playlists/` directory in the repository and drop one or more exported JSON backups into it. You can also add one playlist per file using the fields below. On startup, each new filename fills the free slots it specifies. Saved slots take precedence, and later app edits and deletions survive restarts. To seed another slot, use a new filename and a free slot number from 1 to 12. Git ignores the entire directory.

```json
{
  "slot": 5,
  "name": "80s round",
  "playlist": "https://open.spotify.com/playlist/AAAAAAAAAAAAAAAAAAAAAA",
  "pattern": "Three lines",
  "song_total": 25
}
```

## Run a music bingo round

- Give each player a distinct card generated from the playlist for that round. Announce the winning pattern before playback. A line usually means a row, column, or diagonal. For double or triple bingo, players complete two or three distinct lines on the same card. Other patterns include four corners and a full card. Agree on the free-space and tie rules in advance.
- Play excerpts and have players mark each song they recognize. Around 20–30 seconds per excerpt is a common starting point. Run a practice excerpt if the group is new to the format.
- When someone calls bingo, select **BINGO** and check their winning squares against the current round's played songs. If you announce a second pattern using the same cards, choose **Resume** so the played list and timer carry on. Start a new playlist round when you hand out a new set of cards. [Music Bingo Card Generator](https://musicbingogenerator.com/), [Music Bingo rules](https://www.music-bingo.org/), [Geeks Who Drink host handbook](https://sites.google.com/geekswhodrink.com/qmhandbook/music-bingo-handbook/hosting-a-music-bingo-event), [Fat City Music Bingo rules](https://www.fatcityentertainment.com/music-bingo-rules.html)

### Optional cards and guest calls

- Before starting a round, open **Bingo tools**, paste one `Title – Artist` per line, load a CSV with `title,artist` headers, or load a Playlist JSON file from your Spotify account data. For a Spotify export, choose the playlist and select **Use selected songs**. The browser reads the file locally and sends only the selected song list to the controller when you generate cards. Choose a grid size and the number of cards. **Print cards / Save as PDF** opens the browser's print dialog. The deck belongs to the next round you start. It stays in memory while the server is running. [Spotify account data](https://support.spotify.com/de/article/understanding-your-data/)
- To verify a paper card, enter its number under **Check card**. The app matches title and artist against the round's played songs. If different track IDs share the same title and artist, check that cell manually. The host still confirms Bingo.
- In LAN mode, the host can enable **Guest bingo calls** after starting a round. Guests scan the TV QR and enter a table number. The host opens a claim from the inbox to pause the round and show the review message on TV. Paper cards and calling out remain available.
- If playlist start is refused, load the intended playlist in Spotify and choose **Use current Spotify queue** in the controller. A confirmation reminds you to check the queue.

## Phone remote

Run `./start.sh --lan` on the Mac and keep that terminal open. Join the same Wi-Fi from Safari or Chrome, open the private IPv4 URL printed by the app, and enter the six-digit **Host PIN**. Use the same PIN on the Mac. Your browser stays signed in when you reload the tab. Restarting the server generates new PINs and ends existing sign-ins. If the Mac switches networks, restart the server to pick up the current addresses.

Use **Connect devices** on the host dashboard to jump to **Preflight check**. It shows player availability, the Mac's selected output, and whether a phone remote and TV viewer have checked in recently. In LAN mode the QR codes open the two views. A signed-in host can select **Show TV PIN** and enter that PIN on the TV. The Host PIN is shown in the launch terminal. The optional **Test track change** takes you to the next song and pauses the player. Run it before starting a round, with Spotify already paused. The next song may briefly be audible.

Use LAN mode only on a trusted local network. It uses plain HTTP, so people who can observe that network can read the PIN and session data. Keep the Host PIN private and use loopback mode for public or guest Wi-Fi. Keep the server off the public internet, including router port forwarding, tunnels, and public proxies. Audience mode is a visual setting. Anyone who signs in with the Host PIN can see the track and control the session.

If Chrome shows `ERR_LOCAL_NETWORK_PERMISSIONS_MISSING`, grant the browser **Local network** or **Nearby devices** access in the phone's app permissions, then open the printed `http://` address directly. On iPhone, check **Settings → Privacy & Security → Local Network** if the browser is listed. [Android local network permissions](https://developer.android.com/privacy-and-security/local-network-permission), [Apple local network permissions](https://support.apple.com/en-us/102229)

### TV viewer

Open the printed `/viewer` address in the TV browser on the same Wi-Fi. On Fire TV, open the Internet (Amazon Silk) app and enter the address in its address bar. Use the separate six-digit **TV viewer PIN** printed on the Mac. It grants read-only access to the countdown, round, and winning pattern. On the host dashboard, **Reveal on TV** shows the current song and artist, and **Hide on TV** hides them again. The next song starts hidden. [Amazon Silk on Fire TV](https://digprjsurvey.amazon.com/csad/help/node/TZ6CJ7nVQJW26yiItl)

Choose **Show phone pairing QR** on the TV's sign-in screen. Scan it in the browser you use for the host dashboard and tap **Approve TV**. If the browser needs the Host PIN, **Sign in and approve** completes both actions. The TV connects automatically with read-only access. The code expires after two minutes and can be used once. **Use TV PIN instead** opens the on-TV PIN form.

To test on one Mac, sign in as host at the Wi-Fi address, open the TV view in another tab, generate the QR code, then select **Open approval link on this device**.

Press **BINGO** to pause and check the winning card. Press the same button again to open **Sicher beenden?**. Enter the winner if desired, then choose **Gewinn bestätigen**. The TV shows the winner and thank-you message for four seconds, then lists the round's played songs once in chronological order at three seconds per title. A TV page reload joins the credits in progress.

Use **Abspann überspringen** on the host dashboard to end the scrolling credits early. After the credits finish or are skipped, **Songliste am TV anzeigen** opens the complete list of played songs from the finished round. The same button hides it again.

Edit **Gästeliste und Abspann** in settings and enter one name per line. Press **Willkommen** to save any changes and display each guest's name for three seconds on the TV. The welcome leaves playback controls and timing as they were.

The TV heading shows the saved playlist name. If the TV starts its screensaver, look for **Display & Sounds → Screensaver → Start Time → Never** or disable **Ambient Experience** if that is what appears. Check the TV's sleep timer if the panel goes black. A page served over the local HTTP address cannot request the browser's Screen Wake Lock. [Grundig Fire TV manual](https://manuals.grundig.com/fileadmin/Export/Manuals/TRD/01_TRD000_de.pdf), [Amazon Ambient Experience](https://digprjsurvey.amazon.com/csad/help/node/G2XGAC3JW2FRVLRF), [Screen Wake Lock secure-context requirements](https://developer.mozilla.org/en-US/docs/Web/API/Screen_Wake_Lock_API)

### Pick a speaker

In **Session settings → Mac audio output**, refresh the list, pick a device, and choose **Use speaker**. The control sets the Mac's system playback output and works from the phone as well. Connect Bluetooth, USB, or other output devices to the Mac first. If you use Spotify Connect or a Sonos device selected through Spotify, choose that device in Spotify. The Mac output list only shows devices that macOS exposes through Core Audio.

## Emergency terminal controls

Stop the web process first to release the Spotify lock.

```sh
uv run python -m timed_media.cli --duration 30 --gap 3
uv run python -m timed_media.cli --duration 45 --gap 5 --offset 30
```

Type a key followed by Return. **p** pauses, **r** resumes, **b** pauses for bingo, **n** advances, **v** goes back, **s** restarts, and **q** quits. Ctrl+C or Ctrl+D also pauses playback and exits. Use `--continue-current` to play the first song from its current position. Try the controls without audio using `uv run python -m timed_media.cli --mock`.

## Troubleshooting and limits

The launch terminal shows playlist starts and switches, confirmed song starts with artist and timing, and playback failures. The default is `info`. Run `./start.sh --lan --log-level debug` to see excerpt play time, gap duration, Spotify pause confirmation time, and track transition time separately. Use `--log-level warning` to show warnings and errors only. The supported levels are `debug`, `info`, `warning`, `error`, and `critical`. Playback logs stay in the Mac terminal and include song titles even when the TV hides them.

- Run `./scripts/diagnose-macos.sh` to read Spotify's status, selected track, and timing. Leave Spotify open and select a playable track. If Automation permission is denied, check the terminal's entry in System Settings.
- An ambiguous track change or failed seek stops the schedule. Check the player and select a track before starting again. Adjacent duplicate tracks are kept when Spotify's position reset makes the transition detectable. Spotify provides a track identifier, and consecutive identical entries at nearly the same position can be indistinguishable. Spotify also provides no reliable playlist-exhaustion signal through this integration.
- Spotify may start audio when advancing or after a natural track end. The controller confirms track changes and can reuse a song that is already playing at the desired position. Seeking can require an additional pause, and a brief lead-in is possible. The elapsed duration is approximate and depends on Spotify and AppleScript response time.
- Keep the Mac awake and Spotify running during the event. The Mac's audio output is the baseline setup. Spotify Connect and Sonos timing and seeking are unverified.
- When a media command fails, the controller tries to pause and displays the error. Session failures are also logged in the launch terminal with the round, song, playback phase, and timing settings. If the app or player becomes unreachable or is force-killed, check the Spotify controls directly.
- If Spotify has already selected the next song after a transition error, **Continue this round** plays the current Spotify queue and keeps the round and its history. Use the selected-playlist start to begin a separate round.
- Only one controller process can own Spotify for the logged-in user. The browser and CLI share that process lock. Multiple browsers connected to one web server see the same session.

## Local HTTP API

The UI reads `GET /api/status` for the session state, player status, track, position, both countdowns, song number, configuration, and errors. `GET /api/history` returns all played entries in order. `GET /health` checks the HTTP process, and `GET /api/config` returns the current settings.

In LAN mode, send the PIN as a JSON string in the `pin` field to `POST /api/auth/host` or `POST /api/auth/viewer` and use the returned session token as `Authorization: Bearer <token>` for subsequent API requests. Send `X-Timed-Media-Control: 1` with mutations, including sign-in. Set defaults with `PUT /api/config` or pass the same JSON to `POST /api/session/start` to apply settings and start atomically. Accepted fields are `duration` (1–3600 seconds), `gap` (0–300 seconds), `fade` (boolean), `start_mode` (`beginning`, `continue`, or `offset`), and `offset` (0–86400 seconds).

Other POST actions are `/api/session/{pause,resume,restore,stop}`, `/api/playback/{next,previous,restart,full-song}`, `/api/bingo`, and `/api/history/clear`. Conflicting actions return HTTP 409, validation errors return 422, and media errors return 503.

`GET /api/playlists` lists saved slots. `GET /api/playlists/export` returns the versioned JSON backup, and `PUT /api/playlists` validates that format and replaces all saved slots. Use `PUT` or `DELETE /api/playlists/{slot}` to edit one, and `POST /api/playlists/{slot}/{open,start,use-current,reset}` to prepare, begin, or reset a round. Delete and reset require a JSON confirmation with the exact playlist name and URI. The start routes accept the same settings JSON as session start. `GET /api/audio` returns the Mac's output devices and selected device, and `PUT /api/audio` accepts the numeric `device` ID.

`GET /api/viewer` returns the read-only view under the separate TV token. `POST /api/viewer/reveal` requires the host token and the current round and song numbers for the visibility change.

## Media terms and license

This independent MIT-licensed project controls an open desktop player through macOS Automation. It handles playback commands and metadata locally. It does not capture or distribute audio, use Spotify credentials, or call the Spotify Web API.

Spotify's service terms limit use to personal, non-commercial use, and Spotify's Developer Policy restricts games using the Spotify Platform. Check the terms applicable to your use, particularly for music games, public playback, and distribution of a Spotify integration. Desktop automation alone does not establish permission. The backend contract can also support other players or lawfully obtained local audio in a future implementation. [Spotify terms for Germany](https://www.spotify.com/de/legal/end-user-agreement/), [Spotify Developer Policy](https://developer.spotify.com/policy)

[MIT license](LICENSE)
